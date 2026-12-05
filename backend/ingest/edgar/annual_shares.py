"""Annual-cover shares for the DARK names (Retrieval Slice 1) — 20-F/40-F, FLAG-only by construction.

A basket name with NO 10-K/10-Q (a foreign private issuer) gets an honest, current shares-outstanding
count — and therefore a market cap — from the cover of its latest annual foreign filing (20-F or 40-F),
at tier FLAG, carrying its located cover passage and its age. Roughly a fifth of a real basket was dark
this way. The rules below are canon in ``docs/EXTRACTOR_ANNUAL.md`` ("The annual-cover path"); the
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
from dataclasses import dataclass, replace
from datetime import date
from fractions import Fraction
from typing import Any

from domain import ads
from domain.config import DEFAULT_EXTRACTOR_CONFIG, ExtractorConfig
from domain.extraction import ExtractedFact, ExtractionResult, LocatedPassage, Tier
from domain.market_time import market_today
from ingest.edgar import ads_ratio
from ingest.edgar import class_economics as ce
from ingest.edgar import cover_dates as cd
from ingest.edgar import cover_statements as cs
from ingest.edgar import inline_xbrl as ix
from ingest.edgar import interim_6k as i6
from ingest.edgar.ads_ratio import AdsReading
from ingest.edgar.client import EdgarClient
from ingest.edgar.converts import clean_filing_text
from ingest.edgar.extract import (
    CLASS_ECONOMICS_CONFLICT,
    CLASS_ECONOMICS_UNREAD,
    CLASS_WEIGHTED,
    CLASS_ZERO_BY_DENIAL,
    COVER_AFTER_FILING,
    _doc_url,
    companyfacts_url,
    refused_cover_note,
    screen_cover_rows,
)
from ingest.edgar.share_age import apply_age_limit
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


def ads_reading_at(
    annual_text: str,
    at: date,
    *,
    has_f6_filing: bool,
    cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG,
) -> AdsReading | None:
    """The annual filing's ADS reading for a count dated ``at`` (``_detect_ads_ratio``): W3's 6-K count takes the
    20-F's ratio IN FORCE ON THE 6-K'S DATE, a change between the two dates included. ``None`` when the cover
    instruction is not located (no registration block to read)."""
    m = _COVER_INSTRUCTION_RE.search(annual_text) or _COVER_INSTRUCTION_ALT_RE.search(annual_text)
    if m is None:
        return None
    return _detect_ads_ratio(annual_text, m.start(), has_f6_filing, cfg, at)


def ads_reading_in(
    text: str, at: date, *, cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG
) -> AdsReading:
    """The ADS reading a document states in its OWN text for a count dated ``at``, with no cover block and no F-6
    evidence (``_detect_ads_ratio`` over the whole text): a 6-K's statement of its ratio ("each ADS represents 600
    ordinary shares"). Status ``None`` when the text states no ratio."""
    return _detect_ads_ratio(text, 0, False, cfg, at)


# --- the share basis a cover count is stated on (migration 0229, ``domain.ads.count_scale``) ----------------------
#
# A filing made after a split often states a count DATED before the split already on the post-split basis (SMX's
# 20-F cover: "On December 31, 2025, the issuer had 1,795,943 Ordinary Shares … (post-4.8828125:1 reverse stock
# split effective February 17, 2026)"). The extractor sets ``count_basis_date`` only when the count's own located
# cover passage says post-split AND names the split's date; post-split wording with no readable date is flagged
# ``count-basis-unread`` and sets nothing (the cap then stays withheld until the steward settles it).
COUNT_BASIS_UNREAD = "count-basis-unread"
_POST_SPLIT_RE = re.compile(
    r"\bpost[-\s]+(?:[\d.,]+\s*(?::|-?\s*for\s*-?|to)\s*[\d.,]+\s+)?(?:(?:reverse|forward)\s+)?"
    r"(?:(?:stock|share)\s+)?split\b",
    re.I,
)
# how far past the post-split words the split's date may sit, cut at the parenthesis or the sentence's end
_BASIS_DATE_SPAN = 120
_BASIS_STOP_RE = re.compile(r"\)|\.\s+[A-Z]")


def count_basis(passage: str, count_date: date, filed: date) -> tuple[date | None, str | None]:
    """(``count_basis_date``, flag) from a count's own cover passage: the split date the post-split words name, when
    it is after ``count_date`` and on or before ``filed``; ``(None, COUNT_BASIS_UNREAD)`` for post-split words with
    no such date; ``(None, None)`` for no post-split words, or a split on or before the count's date (the count is
    already on its own date's basis). Pure."""
    m = _POST_SPLIT_RE.search(passage)
    if m is None:
        return None, None
    tail = passage[m.end() : m.end() + _BASIS_DATE_SPAN]
    stop = _BASIS_STOP_RE.search(tail)
    if stop is not None:
        tail = tail[: stop.start()]
    d = cd.first_date(tail)
    if d is None or d > filed:
        return None, COUNT_BASIS_UNREAD
    if d <= count_date:
        return None, None
    return d, None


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
    # older program beside a listed ADS is a conflict, never a termination)
    ended = ads_ratio.read_terminations(text)
    if ended:
        t = max(ended, key=lambda x: x.effective)
        if _ADS_MENTION_RE.search(region):
            return _unread(
                f"a sentence states the ADR program was terminated on {t.effective.isoformat()} "
                f'("{t.sentence[:160]}") while the cover still lists an ADS',
                hits,
                (t.sentence, t.offset),
            )
        return AdsReading(
            "terminated",
            None,
            t.effective,
            ("ads-terminated",),
            f'the ADR program was terminated on {t.effective.isoformat()} ("{t.sentence[:200]}"): the count '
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
    if changes.loose and not changes.changes:
        # a ratio change the reader can neither order nor date, and no readable change beside it: the ratio in
        # force on the count's date is unknown (the issue log's cut LGHL quote: "from one (1) ADS representing one (1)
        # Class A ordinary shares to one (1) ADS representing thirty two thousand and five hundred (32,500)")
        return _unread(
            f'a ratio-change sentence cannot be read with its date ("{changes.loose[0][3][:160]}")',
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
    placed = [
        c
        for c in changes.changes
        if c.month_only and c.effective.replace(day=1) <= count_date <= c.effective
    ]
    if placed:
        # a change dated by its month alone, in the count's own month: before or after the count is unknown
        return _unread(
            f"a ratio change dated only by its month ({placed[0].effective:%B %Y}) falls in the count's month",
            hits,
            (placed[0].sentence, placed[0].start),
        )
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


# THE PRINTED CLASSES (steward W1, 2026-11-30): a cover that prints each class beside its own count ("191,525,129
# Ordinary Shares and 1,499,800 Class F Shares", LAES; "426,129,798 Class A Shares 261,425,110 Class B Shares", GRFS)
# names its classes in words, whatever its inline XBRL calls them (GRFS tags its Class B as
# ``ifrs-full:PreferenceSharesMember``). The words after a count, up to "shares" or "stock", name its class.
_PRINTED_CLASS_RE = re.compile(
    r"^\s*(?:shares of (?:the (?:issuer|registrant)['’]s )?)?((?:[A-Za-z][\w’'-]*[\s,]+(?:and\s+)?){0,7}?)"
    r"(shares?|stock)\b",
    re.I,
)
_NOT_A_CLASS_RE = re.compile(r"\bADSs?\b|\bADRs?\b|depositary|preferred|preference|warrant", re.I)
_COVER_END_RE = re.compile(r"Indicate by check mark", re.I)
_INCLUDED_COUNT_RE = re.compile(
    r"\b(?:including|includes|included|inclusive\s+of)(?:\s+(?:an?\s+)?(?:aggregate\s+of|total\s+of))?\W*$",
    re.I,
)


@dataclass(frozen=True)
class _Printed:
    """The classes a cover prints beside their counts, and the printed total of them when it prints one."""

    classes: list[ce.ShareClass]
    total: ce.ShareClass | None = None


def _printed_classes(segment: str) -> _Printed | None:
    """The classes the cover prints, each beside its own count, or None unless it prints two or more distinct classes
    of common stock and names no class twice (a class printed at two dates is a dating question, not a class one).

    A printed count equal, exactly, to the sum of all the others is their total ("156,145,167 ordinary shares ...
    being the sum of 129,146,306 Class B ordinary shares ... and 26,998,861 Class A ordinary shares", HSAI): never a
    class of its own, never added to its parts; it is kept beside them as a check (``_Printed.total``).
    """
    found = _printed_found(segment)
    total = next(
        (c for c in found if len(found) >= 3 and c.value == sum(x.value for x in found) - c.value),
        None,
    )
    parts = [c for c in found if c is not total]
    ids = [(c.letter, c.words, c.generic) for c in parts]
    if len(set(ids)) < 2 or len(set(ids)) != len(ids):
        return None
    return _Printed(parts, total)


def _printed_letter(segment: str) -> str | None:
    """The one class letter every count the cover prints is named by, or None. DCX prints "19,560,823 class A ordinary
    shares issued and 19,560,821 class A ordinary shares outstanding": one class, so its count pairs with the
    statements' Class A, never with all their classes summed (steward W2)."""
    found = _printed_found(segment)
    letters = {c.letter for c in found}
    if not found or len(letters) != 1 or None in letters:
        return None
    return next(iter(letters))


def _printed_found(segment: str) -> list[ce.ShareClass]:
    """Each printed count named by the words after it as a class (ADS lines, preferred shares, warrants and a count
    the one before includes are not)."""
    end = _COVER_END_RE.search(segment)
    seg = segment[: end.start()] if end else segment
    found: list[ce.ShareClass] = []
    for n in _COUNT_RE.finditer(seg):
        if _INCLUDED_COUNT_RE.search(seg[max(0, n.start() - 30) : n.start()]):
            # a count the cover says the one before includes is a part of it, never a class (steward W2: TOYO's
            # "including 1,046,957 unvested restricted shares", LZM's "includes 1,725,000 ... held in escrow")
            continue
        m = _PRINTED_CLASS_RE.match(seg[n.end() : n.end() + 120])
        if m is None:
            continue
        phrase = f"{m.group(1)}{m.group(2)}"
        if _NOT_A_CLASS_RE.search(phrase):
            continue
        value = float(re.sub(r"[,\s ]", "", n.group(0)))
        c = ce.class_from_phrase(phrase, re.sub(r"\s+", " ", phrase).strip(" ,"), value)
        if c is not None:
            found.append(c)
    return found


def _economics(
    classes: list[ce.ShareClass], text: str, cfg: ExtractorConfig
) -> tuple[ce.Weighting, list[str]]:
    w = ce.weigh(classes, text, cfg=cfg)
    if w.conflict:
        return w, [CLASS_ECONOMICS_CONFLICT]
    if w.unresolved:
        return w, [CLASS_ECONOMICS_UNREAD]
    return w, [
        *([CLASS_WEIGHTED] if w.ratio else []),
        *([CLASS_ZERO_BY_DENIAL] if w.zero_by_denial else []),
    ]


@dataclass(frozen=True)
class _StatementsCheck:
    """The cover checked against the filing's own financial statements (steward W2, ``cover_statements``): the
    verdict, and the value it offers (the cover's, the statements' outstanding count weighed like the cover, or
    None)."""

    verdict: cs.Verdict
    value: float | None


def _w2_cover(
    raw: str | None,
    report_date: date,
    classes: list[ce.ShareClass] | None,
    cover_value: float | None,
    printed_letter: str | None = None,
) -> tuple[list[cs.CoverClass], list[str] | None, float | None]:
    """The cover's counts to pair with the statements, keyed like the statements' tags: through the cover's own
    inline members (GRFS prints "Class A Shares" but tags ``ifrs-full:OrdinarySharesMember``, as its statements do).
    With W1's classes: each class matched to the one inline cover count of the same value, and ``keys`` gives each
    class's key in W1's order; a class with no single match leaves the classes compared as one total (``keys`` None),
    and when the cover's own tags sum to another figure, that figure is returned third (the classes read from the
    printed cover are not what the cover tags). Without: the one count, or the inline classes that sum to it; a
    single count the cover's words name as one lettered class (``printed_letter``, DCX's Class A) is that class.
    ``report_date`` here is the date the cover's own counts are tagged at (``_cover_instant``).
    """
    inline = cs.read_cover_classes(raw, report_date) if raw is not None else None
    if classes is not None:
        found = [[c for c in inline or () if c.value == cls.value] for cls in classes]
        keys = [m[0].key for m in found if len(m) == 1]
        if len(keys) == len(classes) and len(set(keys)) == len(keys):
            return [m[0] for m in found], keys, None
        total = sum(cls.value for cls in classes)
        tagged = sum(c.value for c in inline) if inline else None
        cover = [cs.CoverClass("", "the cover's classes", total)]
        return cover, None, tagged if tagged is not None and tagged != total else None
    if cover_value is None:
        return [], None, None
    if inline and sum(c.value for c in inline) == cover_value and len(inline) > 1:
        return list(inline), None, None
    if printed_letter is not None and (
        not inline or [c.key for c in inline] in ([""], [printed_letter])
    ):
        return [cs.CoverClass(printed_letter, f"Class {printed_letter}", cover_value)], None, None
    if inline and sum(c.value for c in inline) == cover_value:
        return list(inline), None, None
    return [cs.CoverClass("", "common stock", cover_value)], None, None


def _cover_instant(raw: str | None, report_date: date) -> date:
    """The date the cover's own counts are tagged at: the period of report when the cover tags a count there, else
    the one later date it tags them at (XNDU's 20-F for 2025 tags its post-listing classes at 2026-04-02, when its
    statements show the shell's single share). The statements are read at the same date, never another.
    """
    if raw is None:
        return report_date
    instants = {
        f.context.instant
        for f in ix.read_facts(raw, frozenset({ix.COVER_CONCEPT}))
        if f.context.instant is not None and f.value is not None
    }
    if report_date in instants or len(instants) != 1:
        return report_date
    return next(iter(instants))


def _statements_check(
    raw: str | None,
    report_date: date,
    annual_ref: str,
    segment: str,
    classes: list[ce.ShareClass] | None,
    cover_value: float | None,
    words: str,
    companyfacts: dict[str, Any] | None,
    accession: str | None,
    cfg: ExtractorConfig,
    weighting: ce.Weighting | None = None,
    at: date | None = None,
) -> _StatementsCheck | None:
    """Pair the cover with the statements' outstanding and issued counts, read the cover's own wording, and decide
    (``cover_statements.decide``). A reconciled cover offers the statements' outstanding count per class, weighed by
    the same words as the cover (``class_economics.weigh``): a class the words do not decide leaves no value. A class
    the weighing leaves out (weight 0, or a token class) is not compared: it is not in the count (WSHP's trust-held
    Class B, which its balance sheet shows as nil). ``at``: the date of the count offered (steward W3: the date its
    own sentence prints, or the cover tags' date for a bare count); the statements are read there and nowhere else.
    """
    at = at if at is not None else _cover_instant(raw, report_date)
    cover, keys, tagged = _w2_cover(raw, at, classes, cover_value, _printed_letter(segment))
    if not cover:
        return None
    left_out: list[cs.CoverClass] = []
    if weighting is not None and keys is not None:
        out_of_count = {i for i, w in enumerate(weighting.classes) if w.how in ("none", "token")}
        left_out = [c for i, c in enumerate(cover) if i in out_of_count]
        compared = [c for i, c in enumerate(cover) if i not in out_of_count]
        if compared:
            cover = compared
        else:
            left_out = []
    if tagged is not None:
        # PRE prints "16,874,089 ordinary shares ..., being the sum of 15,293,117 Class A ... 1,580,972 Class B":
        # a total beside its parts reads as three classes. The cover's own tags say otherwise: no value.
        note = (
            f"The classes read from the printed cover sum to {cover[0].value:,.0f}, but the cover's own inline XBRL "
            f"tags {tagged:,.0f}; no value is offered."
        )
        return _StatementsCheck(cs.Verdict((cs.COVER_TAGS_DISAGREE,), None, note), None)
    counts = (
        cs.read_statement_counts(raw, at, annual_ref)
        if raw is not None
        else cs.StatementCounts(at, {}, {})
    )
    crossed = cs.cross_check(cover, counts)
    if left_out:
        # a class the weighing leaves out is still the cover's: the statements counting it is not a class missing
        # from the cover (AGMH's Class B, weighted 0 by its Item 10 words)
        kept = {c.key for c in left_out}
        crossed = replace(crossed, extra=tuple(s for s in crossed.extra if s.key not in kept))
    check = cs.by_companyfacts(crossed, cs.companyfacts_outstanding(companyfacts, at, accession))
    end = _COVER_END_RE.search(segment)
    verdict = cs.decide(check, cs.cover_wording(segment[: end.start()] if end else segment))
    if at != report_date:
        verdict = replace(
            verdict,
            note=f"{verdict.note} The count offered is dated {at.isoformat()}, after the period of report; the "
            "statements were read at that date.",
        )
    if left_out:
        named = "; ".join(f"{c.label} {c.value:,.0f}" for c in left_out)
        verdict = replace(
            verdict,
            note=f"{verdict.note} Not compared, being outside the count by the weighing: {named}.",
        )
    if verdict.offer == "cover":
        return _StatementsCheck(verdict, cover_value)
    if verdict.offer != "net" or check.net is None:
        return _StatementsCheck(verdict, None)
    net = {c.key: c.value for c in check.net}
    if classes is not None and keys is not None:
        # a class left out of the comparison keeps its cover count: the weighing leaves it out again
        weighed = ce.weigh(
            [
                replace(cls, value=net.get(k, cls.value))
                for cls, k in zip(classes, keys, strict=True)
            ],
            words,
            cfg=cfg,
        )
        return _StatementsCheck(verdict, weighed.figure)
    if classes is None and len(check.net) == 1:
        return _StatementsCheck(verdict, check.net[0].value)
    # two or more classes the cover's own reading did not weigh: no value, never a plain sum
    return _StatementsCheck(verdict, None)


def _dating_words(
    dating: cd.CoverDating,
    newest: cd.DatedReading | None,
    cf: tuple[float, date] | None,
    winner: str,
    statements: _StatementsCheck | None,
    value: float | None,
    asof: date,
) -> tuple[str, list[str]]:
    """The note sentences and flags of the cover's dating (steward W3): the date the offered count's own sentence
    states (``date-from-filing-day`` for "the day of the filing"), the older readings beside it; a cover whose counts
    cannot be paired with their dates (``count-date-ambiguous``) or are dated after the filing; a bare count dated by
    the statements, or flagged ``count-undated`` with ``asof`` (the cover tags' date, else the period end) as a
    provisional date; and companyfacts dating a count the cover prints at another date (``cover-date-disagrees``,
    SCAG)."""
    flags: list[str] = []
    parts: list[str] = []
    if newest is not None:
        own = next(d for d in newest.dates if d.day == newest.asof)
        if newest.how == "filing-day":
            flags.append(cd.DATE_FROM_FILING_DAY)
            parts.append(
                f'The count offered is dated by its own sentence, "as of {own.text}": the filing date, '
                f"{newest.asof.isoformat()}."
            )
        else:
            parts.append(f'The count offered is dated by its own sentence ("{own.text}").')
        if dating.older:
            older = "; ".join(
                f"{', '.join(c.shown for c in r.counts)} as of {r.asof.isoformat()}"
                for r in dating.older
            )
            parts.append(f"The cover also prints {older} (older, not offered).")
    if dating.ambiguous:
        flags.append(cd.COUNT_DATE_AMBIGUOUS)
        parts.append(
            "A cover sentence states more than one date and its counts cannot be paired with them"
            + ("; no value is offered." if newest is None else "; its counts are not offered.")
        )
    if dating.after_filing:
        flags.append(COVER_AFTER_FILING)
        refused = "; ".join(
            f"{', '.join(c.shown for c in r.counts)} as of {r.asof.isoformat()}"
            for r in dating.after_filing
        )
        parts.append(f"Refused, dated after the filing: {refused}.")
    if newest is None and not dating.ambiguous and not dating.after_filing and winner == "cover":
        if statements is not None and cs.STATEMENTS_AGREE in statements.verdict.flags:
            parts.append(
                "The cover prints no date beside its count; the financial statements' outstanding count at "
                f"{asof.isoformat()} agrees, which dates it."
            )
        elif statements is not None and statements.verdict.offer == "net":
            parts.append(
                "The cover prints no date beside its count; the count offered is the financial statements' own, "
                f"dated by them ({asof.isoformat()})."
            )
        elif value is None:
            parts.append(
                "The cover prints no date beside its count (no value is offered, for the reasons above or below)."
            )
        else:
            flags.append(cd.COUNT_UNDATED)
            parts.append(
                "The cover prints no date beside its count and no statement count at that date agrees, so the "
                f"date {asof.isoformat()} (the cover tags' date, else the period end the SEC instruction names) is "
                "provisional: confirm it against the filing."
            )
    if cf is not None and dating.readings:
        printed_at = {c.value: r.asof for r in dating.readings for c in r.counts}
        if cf[0] in printed_at and printed_at[cf[0]] != cf[1]:
            flags.append(cd.COVER_DATE_DISAGREES)
            parts.append(
                f"companyfacts dates {cf[0]:,.0f} {cf[1].isoformat()}, but the cover prints that count as of "
                f"{printed_at[cf[0]].isoformat()}: the cover's own pairing is used."
            )
    return (" " + " ".join(parts)) if parts else "", flags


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
    notes_text: str | None = None,
    notes_ref: str | None = None,
    annual_accession: str | None = None,
    filed: date | None = None,
) -> list[ExtractedFact]:
    """Pure + deterministic: (companyfacts-or-None + the CLEANED annual filing text) -> the one
    shares_outstanding FLAG candidate, or ``[]`` when the cover cannot be read (FAIL CLOSED — the
    caller stamps the honest empty reason). ``report_date`` is the filing's PERIOD OF REPORT — what
    the SEC instruction dates the cover count to; ``today`` ages the chosen count for the staleness
    flag + the note (time is a parameter, never an implicit now). ``has_f6_filing`` = an F-6-family
    registration exists on EDGAR for this issuer — POSITIVE ADR evidence for the ratio detector
    (spec §10; its absence proves nothing and is never used as a negative). ``raw``: the same
    document's raw text, whose inline XBRL may tag the cover per class (``_inline_classes``); None reads
    the cleaned text alone. ``notes_text``: more of the same filing's cleaned text to read class economics from (a
    40-F's financial-statements exhibit, already fetched for the runway path, at ``notes_ref``); never a count.
    ``annual_accession``: the filing's accession, which picks companyfacts' outstanding row from this filing when the
    document tags none (``cover_statements.by_companyfacts``). ``filed``: the filing date, what "as of the day of the
    filing" means and the bound no cover date may pass (``today`` when omitted).

    THE DATED READING (steward W3, ``cover_dates``): every count is paired with the date its own sentence states, and
    the newest reading is offered at that date (SHMD's filing-day count, XNDU's April 2). A cover that prints no date
    is read at the period of report and dated only if the statements agree there, else ``count-undated``.

    THE STATEMENTS CHECK (steward W2, ``cover_statements``): the cover is checked against the same filing's
    financial statements. Agreement adds ``statements-agree``, which the annual share-count rule requires; a cover
    the statements show to be issued offers their outstanding count (``statement-net-offered``); a gap they do not
    explain, or cover wording that includes shares not outstanding, offers no value; no statement figure keeps the
    cover, flagged ``cover-unconfirmed``. A later companyfacts cover count has no statements behind it: it is offered
    flagged ``cover-unconfirmed``.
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
    # ("1,015,513,368 shares of common stock, including 17,371,450 ADSs"), so summing overstates. (Deliberately NOT
    # the 10-Q cover-class behavior: a different form with a different cover convention.) The exception (steward W1,
    # replacing D5's plain sum): a cover that names two or more classes of common stock, printed beside their counts
    # (``_printed_classes``) or tagged per class in its inline XBRL (``_inline_classes``, NVO), offers the classes
    # weighted by the filing's own words (``class_economics.weigh``), still multi-value; a class the words do not
    # decide leaves no value (never the first count: LAES's Class F and GRFS's Class B were left out that way).
    # THE DATED READING (steward W3, S18): each count is paired with the date its own sentence states
    # (``cover_dates``), and the NEWEST reading is the one offered, dated by its own date. A cover that prints no date
    # beside its counts is read as before, at the period of report, dated only if the statements agree (below).
    dating = cd.date_cover(segment, filed or today)
    newest = dating.newest
    unreadable = newest is None and (bool(dating.ambiguous) or bool(dating.after_filing))
    if newest is not None:
        read_seg = segment[newest.start : newest.end]
        printed = list(newest.values)
        cover_asof = newest.asof
    else:
        read_seg = segment
        printed = [float(re.sub(r"[,\s]", "", n.group(0))) for n in nums]
        # no date printed beside the counts: the cover's own inline tags date them when they sit at one later date
        # (XNDU-like, W2's ``_cover_instant``), else the period of report, provisional until the statements agree
        cover_asof = _cover_instant(raw, report_date)
    first_value = printed[0]
    cover_value: float | None = None if unreadable else first_value
    # W1's printed classes, read on the offered reading's own sentences only (a class printed at two dates is two
    # readings, never two classes)
    printed_cover = _printed_classes(read_seg) if len(printed) > 1 and not unreadable else None
    classes = printed_cover.classes if printed_cover is not None else None
    inline = None
    if classes is None and raw is not None and len(printed) > 1 and not unreadable:
        inline = _inline_classes(raw, cover_asof, printed)
        if inline is not None:
            classes = [ce.class_from_member(m, ix.member_label(m), v) for m, v in inline.counted]
    weighting: ce.Weighting | None = None
    economics: list[str] = []
    words = annual_text if not notes_text else f"{annual_text}{ce.TEXT_JOIN}{notes_text}"
    if classes is not None:
        weighting, economics = _economics(classes, words, cfg)
        cover_value = weighting.figure

    cf = _latest_dei_cover(companyfacts)
    # THE RULE IS LATER-AS-OF-WINS, not prefer-the-document (spec §3.4): companyfacts sometimes LAGS
    # the filing (NVMI: cf 29,278,401 @2024-12-31 vs cover 31,780,111 @2025-12-31) and is sometimes
    # FRESHER (CMND: cf 158,076 @2026-01-19 beats the 2025-10-31 cover). A tie prefers the cover —
    # it is the value the located passage shows.
    value: float | None
    statements: _StatementsCheck | None = None
    if cf is not None and cf[1] > cover_asof:
        value, asof, winner = cf[0], cf[1], "companyfacts"
    else:
        value, asof, winner = cover_value, cover_asof, "cover"
        # at the reading's own date: a count dated after the period end has no statement figure behind it
        statements = _statements_check(
            raw,
            report_date,
            annual_ref,
            segment,
            classes,
            cover_value,
            words,
            companyfacts,
            annual_accession,
            cfg,
            weighting,
            at=cover_asof,
        )
        if statements is not None:
            value = statements.value

    flags = ["annual-cover"]
    age_days = (today - asof).days
    if age_days > cfg.annual_stale_cover_days:
        flags.append("stale-cover")
    if cf is not None and cover_value is not None and cf[0] != cover_value:
        flags.append("source-disagreement")
    if len(nums) > 1:
        flags.append("multi-value-cover")
    flags.extend(economics)
    if statements is not None:
        flags.extend(statements.verdict.flags)
    else:
        # a later companyfacts cover count (or a cover with no count to check): no statement stands behind it
        flags.append(cs.COVER_UNCONFIRMED)
    dated_note, dated_flags = _dating_words(
        dating, newest, cf, winner, statements, value, cover_asof
    )
    flags.extend(dated_flags)
    if value is not None and value < cfg.annual_implausible_floor_shares:
        # emitted anyway — recall #9: a suppressed value is worse than a flagged one. The floor is the
        # backstop for garbage being the LATER value (companyfacts `dei` can carry nonsense: QNTM = 12).
        flags.append("implausible-count")

    # the note: the chosen count, its as-of, its AGE IN DAYS, the form — and BOTH values on disagreement
    shown = "no value offered" if cover_value is None else f"{cover_value:,.0f}"
    cover_part = f"{annual_form} cover count {shown} as of {cover_asof.isoformat()}"
    if winner == "cover":
        note = f"{cover_part} ({age_days} days old)"
        if cf is None:
            note += ". No companyfacts to compare (cover-only)."
        elif cf[0] == cover_value:
            note += f"; companyfacts agrees ({cf[0]:,.0f} as of {cf[1].isoformat()})."
        elif cover_value is None:
            note += f"; companyfacts' cover row is {cf[0]:,.0f} as of {cf[1].isoformat()} (not offered)."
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
    note += dated_note
    if "implausible-count" in flags:
        note += (
            f" IMPLAUSIBLY SMALL (< {cfg.annual_implausible_floor_shares:,.0f} shares) — verify "
            "against the cover passage before ratifying; a data-source can carry garbage."
        )
    if weighting is not None:
        how = (
            f"its inline XBRL tags {len(weighting.classes)} classes of common stock"
            if inline is not None
            else f"it prints {len(weighting.classes)} classes of common stock beside their counts"
        )
        note += f" The cover carries more than one count; {how} (the first printed count is {first_value:,.0f}). "
        note += ce.describe(weighting)
        if printed_cover is not None and printed_cover.total is not None:
            note += (
                f" The cover also prints their total, {printed_cover.total.label} {printed_cover.total.value:,.0f}, "
                "not added again."
            )
        if inline is not None and inline.set_aside:
            note += (
                " Set aside, never summed: "
                + "; ".join(
                    f"{ix.member_label(m)} {v:,.0f} ({why})" for m, v, why in inline.set_aside
                )
                + "."
            )
    elif "multi-value-cover" in flags:
        first_offered = statements is None or statements.verdict.offer == "cover"
        note += (
            " The cover carries more than one count (an ADS subset / a second date / classes not named beside "
            "their counts) — the FIRST is "
            + ("offered" if first_offered else "the cover count")
            + ", never a sum; ratify the composition against the passage."
        )
    if statements is not None:
        note += f" {statements.verdict.note}"
        if statements.verdict.offer == "net":
            note += (
                f" Offered: the statements' outstanding count, {statements.value:,.0f}."
                if statements.value is not None
                else " No value offered: the outstanding counts could not be weighed like the cover's classes."
            )
    elif winner == "companyfacts":
        note += " No financial statements stand behind the later companyfacts count; confirm it against its filing."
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
    # 0229: the ratio was read from THIS filing, on its filing date (``domain.ads.ads_divisor``: a live split after it
    # and on or before a later count's date withholds the ratio on that count)
    ads_read_on = filed if ads_status == "known" else None

    # 0229: the share basis the COVER's own count is stated on — only when the cover's count is the one offered
    basis: date | None = None
    if winner == "cover" and (statements is None or statements.verdict.offer == "cover"):
        own = segment[
            (newest.start if newest is not None else 0) : nums[-1].end() + _EXCERPT_TAIL_CHARS
        ]
        basis, basis_flag = count_basis(own, asof, filed or today)
        if basis_flag is not None:
            flags.append(basis_flag)
            note += (
                " The cover says the count is stated after a split but names no readable split date, so the "
                "share basis it is on is UNREAD: while a split falls between the count's date and the filing, "
                "the market cap is withheld until the steward sets it."
            )
        elif basis is not None:
            note += (
                f" The cover states this count on the post-split basis of {basis.isoformat()} (after the count's "
                "date): the market cap scales it from that day, never applying that split twice."
            )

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
    if weighting is not None:
        # the sentences behind each class's weight; one read from ``notes_text`` cites that document
        cut = len(annual_text) + len(ce.TEXT_JOIN)
        for p in ce.passages(weighting, annual_ref):
            if p.offset is not None and p.offset > len(annual_text) and notes_ref:
                p = p.model_copy(update={"source_ref": notes_ref, "offset": max(0, p.offset - cut)})
            passages.append(p)
    if statements is not None:
        # the statement figures the cover was checked against, each where the filing prints it
        passages.extend(statements.verdict.passages)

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
            ads_ratio_read_on=ads_read_on,
            count_basis_date=basis,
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
    row = filings_of(subs, form)[
        0
    ]  # the newest filing of the winning form: the row ``_latest_annual_filing`` read
    when = today or market_today()
    facts = extract_annual_shares(
        _companyfacts_or_none(client, cik),
        text,
        annual_ref=url,
        annual_form=form,
        report_date=report_dt,
        today=when,
        has_f6_filing=has_f6,
        cfg=cfg,
        raw=raw,
        annual_accession=row["accession"],
        filed=date.fromisoformat(row["filed"]),
    )
    if not facts:
        return ExtractionResult(facts=[], empty_reason="cover-not-located")
    facts = with_interim(client, cik, subs, facts, text, cfg=cfg, today=when, has_f6_filing=has_f6)
    return ExtractionResult(facts=[apply_age_limit(f, when, cfg) for f in facts])


def with_interim(
    client: EdgarClient,
    cik: int,
    subs: dict[str, Any],
    facts: list[ExtractedFact],
    annual_text: str,
    *,
    cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG,
    today: date,
    has_f6_filing: bool = False,
) -> list[ExtractedFact]:
    """THE 6-K READER (steward W3, S22, ``interim_6k``): the annual share-count candidate, replaced by the newest tagged
    6-K's count when one is dated after it (always FLAG, the 20-F reading named in its note), or flagged
    ``interim-unread`` when that 6-K cannot be read. No tagged 6-K newer than the candidate: unchanged, no request.
    Cost: the 6-K's index headers and up to ``cfg.interim_scan_max`` documents, cached for good."""
    shares = [f for f in facts if f.fact_type == "shares_outstanding"]
    if len(shares) != 1:
        return facts
    annual = shares[0]
    filing = i6.newest_tagged_6k(subs, after=annual.event_date)
    if filing is None:
        return facts
    # A 6-K that cannot be read (not cached, an SEC error, a budget refusal, a timeout, a parse failure) never fails the
    # company and never hides the 20-F reading: the 20-F candidate stands, flagged ``interim-unread`` with the reason.
    # The reason names the failure's kind only (an exception's text can carry a URL).
    try:
        reading, why = i6.fetch_interim(client, cik, filing, cfg)
        if reading is None or not reading.readable:
            newer = i6.interim_unread(annual, filing, why, reading)
        else:
            # W4: the 20-F's ADS ratio in force on the 6-K's own period end (a change between the two dates included)
            ads_at = ads_reading_at(
                annual_text, reading.period_end, has_f6_filing=has_f6_filing, cfg=cfg
            )
            # 0229: the ratio the 6-K's own text states, if any; one that differs from the 20-F's makes it unread
            ads_own = ads_reading_in(reading.text, reading.period_end, cfg=cfg)
            newer = i6.interim_fact(
                annual,
                reading,
                annual_text=annual_text,
                today=today,
                cfg=cfg,
                ads_at=ads_at,
                ads_own=ads_own,
            )
    except (
        Exception
    ) as exc:  # noqa: BLE001 — the 6-K is optional evidence; the 20-F candidate always stands
        newer = i6.interim_unread(annual, filing, _interim_failure(exc), None)
    return [newer if f is annual else f for f in facts]


def _interim_failure(exc: BaseException) -> str:
    """Why a 6-K could not be read, in a word or two: from the exception's class, never its text."""
    from ingest import CacheMiss

    if isinstance(exc, CacheMiss):
        return "not cached"
    return f"read failed ({type(exc).__name__})"


__all__ = [
    "COUNT_BASIS_UNREAD",
    "ads_reading_at",
    "ads_reading_in",
    "annual_shares_for_security",
    "count_basis",
    "extract_annual_shares",
    "with_interim",
]
