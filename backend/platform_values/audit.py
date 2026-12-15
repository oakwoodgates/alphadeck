"""THE AUDIT of standing share counts (the verify kit, ``docs/PLATFORM_EXTRACTION.md``, "Verifying an extractor
change"): every share count shown today, set by the machine, the steward or carried from V1, re-read against its own
filing and companyfacts FROM THE CACHE (never a request) and checked for the silent errors rule zero names.

Each check is a ``Finding`` with a severity (``high``, ``normal``, ``info``). The checks:

- ``ads-one-unproven``: ADS status ``known`` with ratio 1. The evidence sentence is quoted; HIGH when it carries a
  fraction word (``one-tenth``: today's ratio parser reads it as 1), the filing has a ratio-change sentence (one
  sentence with a change word, the depositary noun, and "ratio" or "represents" with a number:
  ``ratio_change_sentence``), a parenthesized number in the evidence disagrees with 1, or the only ratio statement is
  the registration-table row.
- ``adr-suspected-1to1`` (a HEURISTIC, labeled so): an ``annual-cover`` count with no ADS status whose ticker is five
  letters ending in Y (an OTC ADR's shape) on an OTC or unknown exchange.
- ``first-of-multi-class``: the value is the first printed count of a cover that prints several (all are shown),
  unless the first is the total of the others.
- ``class-sum-unweighted``: the value is a sum of classes (its note says so), every class weighted 1. A check on rows
  stored before class weighting: it keys on the old writers' notes (``_CLASS_SUM_NOTES``), which no writer produces
  any more; a weighted sum ("Share classes, each weighted by the filing's own words:") never raises it.
- ``no-statement-crosscheck`` / ``statement-disagrees``: a 20-F/40-F count with no companyfacts statement tag
  (``us-gaap:CommonStockSharesOutstanding``, ``ifrs-full:NumberOfSharesOutstanding``) dated the same day, or one
  that disagrees beyond its rounding (``statement_precision``: the row's ``decimals``, else the place a figure
  ending in three or more zeros looks rounded at, bounded by the extractor's own 0.1% (``statement_agrees``,
  ``cover_statements.CF_ROUNDED_MAX_GAP``), so the audit never agrees more loosely than the extractor applies).
- ``statements-recheck-disagrees`` / ``own-shares-held``: an ``annual-cover`` count that is its cover's own tagged
  count, run through today's statements check again (``recheck_annual_cover``): the statements disagree unexplained,
  or the filing tags shares the company holds itself beside a cover equal to its issued count. Findings only.
- ``value-not-in-passage``: an annual count companyfacts supplied "CHOSEN over the cover", unless the cited cover
  itself prints the count (or the classes that sum to it) at the stored date (``cover_prints``: BLRX, PLSM, HLN,
  RVSN), or one the cover does not print; never on a value a standing steward correction wrote (a correction differs
  from the cover by design).
- ``stale-18m``: past the extractor's age limit on today (``share_age.past_age_limit``: more than
  ``ExtractorConfig.shares_max_age_days`` days old, the one limit the extractor's offering and the steward's queue use).
- ``split-listed-at-acceptance`` (HIGH): a count with no share basis (``count_basis_date``) whose filing was accepted
  when a live split after the count's date was already on the split list (``basis.split_listed_at_acceptance``, the
  rule the machine and the steward's writes hold such a count by today). A row stored before that rule may be
  post-split and have the split applied again; the steward Fixes the value, stating the count basis.
- ``vendor-gap`` (MUST SEE): the count shown and the latest STORED Massive.com reading (read beside the split list;
  never a request), compared by ``vendor_check.compare_row`` (its units, ADS division, split scaling and
  not-comparable rules), ``differ`` by ``VENDOR_GAP_FACTOR`` or more either way. Never on a value the Stale companies
  tab withholds (no count is shown). Massive.com is evidence: the detail says the count "differs from" its number.
  The key carries the count as compared and the vendor's count, so a keep re-raises when either changes.
- ``carried-v1``: a V1 value (``operator``) with no steward decision and no candidate of its filing behind it.
- ``single-source-auto`` (``info``): a periodic AUTO value read from the companyfacts cover tag alone. Counted in
  the header and listed in the CSV, never in the LOUD table.
- ``source-ref-other-filing`` (``info``, S41): the filing the value cites (``source_ref``) is not the filing that dates
  its publication (``filing_accession``; GFUZ, VTGN). An amended report does this legitimately (ALP, ZENA cite the
  original and are dated by the 20-F/A), so it is listed like ``single-source-auto``, never LOUD and never a
  refusal.

THE STEWARD CHECK (``steward-check``; rule zero: a steward-set value is not proven by having been set). Every
STEWARD-set count is read again by today's extractor, exactly as the snapshot reads it
(``extract_with_annual_fallback`` then ``machine.plan``, on the same cache-only client), and the reading is judged
against the steward's value with the compare's own rules (``verify._same_filing``: the accession, else the date;
``verify.fact_values``: the count, its ADS divisor and its share basis, EXACT, and the day the ratio was read when the
steward's value records one). One class per value (``STEWARD_CLASSES``):

- ``CONFIRMED``: the same filing (or the same as-of date), the same count and divisor, planned ``auto``. Quiet.
- ``CONFIRMED-FLAGGED``: the same, but the extractor still flags it (planned ``flag``). Not loud; listed in its own
  section with the extractor's flags.
- ``DIFFERS``: the same filing or date, another count or divisor. LOUD, HIGH.
- ``UNCONFIRMED``: no value (the extractor's reason and flags quoted), or a reading OLDER than the steward's cited
  document (the detail says the steward's document is newer than what the extractor reads). LOUD.
- ``NEWER-IN-QUEUE``: a reading of a NEWER filing that the steward's queue already holds (the state's pending
  candidate names that filing AND carries the reading's figures: its count, ADS divisor and share basis). Not loud;
  listed.
- ``NEWER``: a newer filing's reading no pending candidate carries, or one whose pending candidate of that filing
  holds other figures (an older reading: the queue would show the steward the old number; the detail says so). LOUD.
- ``UNCHECKED``: the extractor could not run (not cached, no CIK, an error, an ETF). Listed UNAUDITED, never
  confirmed.

A STEWARD-set value whose only findings are structural (``STRUCTURAL``) is quiet only when the extractor confirms it
(or the newer filing waits in the queue): it is listed in "Confirmed by the extractor; structural findings". An
unconfirmed or unchecked one keeps its structural findings loud. A HIGH finding or ``stale-18m`` keeps a value loud
even when confirmed (the HIGH ADS check distrusts the very parser that confirms). Machine and carried values are not
re-extracted and keep their loudness.

A value whose filing or companyfacts is not cached is listed UNAUDITED with the reason (the checks that need no
document still run); it is never skipped.

KEPT AFTER AN AUDIT: a value that would be LOUD, whose CURRENT fact carries an audit finding (``origin='audit'``;
a user's flag never counts, whatever its note) the steward closed ``kept`` with a note opening ``Audit:`` (not reopened since), is listed "kept after an audit" and not raised again, unless something
material changed since the keep. A new fact is a new id, so it never matches. Each note carries ``[key <hex>]``
(``material_key``: the loud checks, which are HIGH, and the steward check's class with the reading's filing and
count, or its no-value reason); a different key re-raises. A note written before the key existed is matched by its
check names alone, and one without a ``steward-check`` never matches a row that has one.

MUST SEE (``must_see``, ``attention``): a layer ON TOP of the loudness above, which it never changes (no severity,
no ``loud``; ``material_key`` changes only for a row carrying ``vendor-gap``, whose key part is the two compared
numbers). A LOUD value is MUST SEE when the number shown may be wrong: a ``steward-check`` ``DIFFERS``; a
``split-listed-at-acceptance`` not settled; any other HIGH finding; a statements gap (``statement-disagrees``,
``statements-recheck-disagrees``) over ``STATEMENT_GAP_MUST_SEE_PCT`` (unmeasured counts as over); or a
``vendor-gap``. A split finding is SETTLED as pre-split (audit loudness only: the writers' hold and the steward's
refusals keep ``basis.split_listed_at_acceptance`` as it is) by TWO numbers: the continuity test
(``split_continuity``: the current version of the company's newest other stored period accepted before the split's
first listing puts the count within ``SPLIT_CONTINUITY_RATIO`` of it, and the split moves a count at least
``SPLIT_CONTINUITY_MIN_FACTOR`` times either way) AND the Massive.com comparison of the count ``agrees``. The
finding stays, listed "settled" with both. A value no machine evidence can confirm or contradict, with nothing
must-see, NEEDS A READER (``needs_reader``: a class sum the extractor cannot weigh, one class of several, a cover
that prints counts other than the value). Every other loud value is quiet. The report lists MUST SEE first.

``apply_flags`` (``--apply --as <steward>``): one AUDIT FINDING (a ``value_flag`` row with ``origin='audit'``,
0228) per LOUD value, as the steward's account, through ``platform_values.flags.raise_audit_finding`` (its lock, its
state read: ``seen_fact_id`` is the value shown), every reason in its note (which opens ``Audit:``); no allowance
charge and no Slack message (both are the user route's). It skips a value that already has an open share-count flag
of either origin (a user's flag or a finding), naming each skipped company and why, and refuses in the nightly
window and while a pass holds the call-of-record lock. It changes no value (invariant 10: a finding is a
recommendation; the steward decides). ``--must-see-only`` raises the MUST SEE values alone, as the Admin button does:
the button raises from the scheduled run's STORED rows (``audit_artifact``, ``raise_targets``), never by running the
audit in a request, and a row whose value changed since the audit read it is skipped.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from domain import ads
from domain.config import DEFAULT_EXTRACTOR_CONFIG, ExtractorConfig
from domain.platform_values import (
    ANNUAL_COVER_SOURCE,
    QUARTERLY_COVER_SOURCE,
    DerivedState,
    ratifier_kind,
)
from domain.settings import get_settings
from domain.splits import ListedSplit
from ingest import CacheMiss
from ingest.edgar import ads_ratio, cover_dates
from ingest.edgar import annual_shares as ann
from ingest.edgar import cover_statements as cs
from ingest.edgar.client import CachedNotFound, InvalidBody
from ingest.edgar.converts import clean_filing_text
from ingest.edgar.share_age import past_age_limit
from platform_values import machine
from platform_values.basis import live_splits_for, split_listed_at_acceptance
from platform_values.extraction import error_reason, extractable
from platform_values.state import read_states
from platform_values.vendor_check import AGREES as VENDOR_AGREES
from platform_values.vendor_check import DIFFERS as VENDOR_DIFFERS
from platform_values.vendor_check import VendorCheck, compare
from platform_values.verify import (
    RecordingClient,
    _day_text,
    _default_extract,
    _divisor,
    _dump_fact,
    _iso,
    _json_safe,
    _require_today_seam,
    _same_filing,
    accession_of,
    doc_cache_key,
    fact_values,
    value_text,
)
from repositories import platform_value_repo as repo
from repositories import vendor_share_repo

NOTE_MAX = 2000  # the flag note's limit (``app.routers.value_flags``: Prose up to 2,000)
NOTE_PREFIX = "Audit:"

HIGH, NORMAL, INFO = "high", "normal", "info"
# The findings about a value's shape, not its reading: on a steward-set value the extractor confirms they go to the
# confirmed table.
STRUCTURAL = frozenset({"class-sum-unweighted", "first-of-multi-class", "no-statement-crosscheck"})

# --- the steward check (the module docstring) ------------------------------------------------------------------------
STEWARD_CHECK = "steward-check"
CONFIRMED = "CONFIRMED"
CONFIRMED_FLAGGED = "CONFIRMED-FLAGGED"
DIFFERS = "DIFFERS"
UNCONFIRMED = "UNCONFIRMED"
NEWER = "NEWER"
NEWER_IN_QUEUE = "NEWER-IN-QUEUE"
UNCHECKED = "UNCHECKED"
STEWARD_CLASSES: tuple[str, ...] = (
    DIFFERS,
    UNCONFIRMED,
    NEWER,
    NEWER_IN_QUEUE,
    CONFIRMED_FLAGGED,
    CONFIRMED,
    UNCHECKED,
)
# The classes under which a steward value's structural findings are quiet.
STEWARD_QUIET = frozenset({CONFIRMED, CONFIRMED_FLAGGED, NEWER_IN_QUEUE})
_EXTRACTOR_NOTE_MAX = 300  # the extractor's note, quoted in a finding
_KEY_RE = re.compile(r"^Audit: \[key ([0-9a-f]+)\]")
_LEGACY_PART_RE = re.compile(r"^([a-z0-9]+(?:-[a-z0-9]+)*): ", re.DOTALL)

# fraction words a ratio phrase can carry; today's parser reads ``one-tenth`` as 1 (it rejects only half, quarter
# and third)
_FRACTION_RE = re.compile(
    r"\b(?:half|quarter|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|twentieth|fortieth|fiftieth|"
    r"hundredth|thousandth)s?\b",
    re.IGNORECASE,
)
# A RATIO-CHANGE sentence (LGHL: "Effective from November 26, 2025, the ratio ... changed from one (1) ADS ..."):
# ONE sentence carrying a change word, the depositary noun, and either the word "ratio" with a number or
# "represent(s/ing)" followed by a number. "Effective tax rate" or "the effective portion of changes in fair value"
# names no ADS; "Each ADS represents one ordinary share" has no change word (it is evidence FOR 1:1).
_CHANGE_WORD_RE = re.compile(r"\bchang(?:e|ed|es|ing)\b", re.IGNORECASE)
_DEPOSITARY_RE = re.compile(r"\bADSs?\b|\bADRs?\b|\bdepositar", re.IGNORECASE)
_NUMBER = r"(?:\d[\d,]*|" + "|".join(sorted(ads_ratio._UNITS, key=len, reverse=True)) + r")\b"
_RATIO_WORD_RE = re.compile(r"\bratio\b", re.IGNORECASE)
_REPRESENTS_NUMBER_RE = re.compile(
    r"\brepresent(?:s|ing)?\W{1,4}(?:\(\s*)?" + _NUMBER, re.IGNORECASE
)
_ANY_NUMBER_RE = re.compile(r"\b" + _NUMBER, re.IGNORECASE)
# a sentence ends at a period that is not part of an ellipsis or a number, followed by white space
_SENTENCE_END_RE = re.compile(r"(?<!\.)\.(?!\.)(?=\s|$)")
_PAREN_INT_RE = re.compile(r"\(\s*([\d,]+)\s*\)")
_STATEMENT_TAGS: tuple[tuple[str, str], ...] = (
    ("us-gaap", "CommonStockSharesOutstanding"),
    ("ifrs-full", "NumberOfSharesOutstanding"),
)
# ``class-sum-unweighted`` is a check on rows STORED BEFORE CLASS WEIGHTING (steward W1, 2026-11-30): the notes below
# are the wording the writers produced when every class of a sum was weighted 1. No writer produces them any more;
# today's weighted sum says "Share classes, each weighted by the filing's own words:" (``class_economics.describe``)
# and never raises it. Kept, not re-keyed: share rows stored before the weighting still carry these notes.
_CLASS_SUM_NOTES = (
    "Multiple share classes",  # the periodic path (companyfacts dual-class or the inline per-class sum)
    "their SUM is offered",  # the annual path's inline per-class cover (D5)
)
_SINGLE_SOURCE_NOTE = (
    "Cover-page shares outstanding as of"  # the periodic AUTO from the dei cover tag alone
)
_CF_CHOSEN_NOTE = "CHOSEN over the"  # the annual path's companyfacts winner ("companyfacts count ... CHOSEN over the")
SOURCE_REF_OTHER_FILING = "source-ref-other-filing"
SPLIT_LISTED = "split-listed-at-acceptance"
CLASS_SUM_UNWEIGHTED = "class-sum-unweighted"
FIRST_OF_MULTI_CLASS = "first-of-multi-class"
VALUE_NOT_IN_PASSAGE = "value-not-in-passage"
_COVER_PRINTS_PREFIX = "the cover prints "  # the printed-counts variant of ``value-not-in-passage``
_GAP_CHECKS = frozenset({"statement-disagrees", "statements-recheck-disagrees"})

# --- must see (the module docstring, "MUST SEE"): a layer ON TOP of the loudness above, never a change to it --------
# PROPOSED, awaiting the operator's sign-off (2026-12-14): a statements gap over this percent of the statement's
# figure may mean a wrong shown number; at or under it the finding is quiet (a rounding, a dated difference).
STATEMENT_GAP_MUST_SEE_PCT = 5.0
# The continuity test of ``split-listed-at-acceptance`` (``split_continuity``), as the audit-noise brief set it
# (2026-12-14), awaiting the operator's sign-off: the count against an earlier stored count accepted before the
# split's first listing must sit within these bounds, and the split must be at least this large either way.
SPLIT_CONTINUITY_RATIO = (Fraction(1, 2), Fraction(2))
SPLIT_CONTINUITY_MIN_FACTOR = Fraction(5)
# what a loud value is, on top of its loudness (``attention``)
MUST_SEE = "must-see"
QUIET = "quiet"
SETTLED = "settled"  # quiet: a ``split-listed-at-acceptance`` the continuity test settles, nothing else must-see
NEEDS_READER = "needs-reader"  # no machine evidence can confirm or contradict it (``needs_reader``)
# ``vendor-gap`` (``vendor_gap``): the count shown and the latest stored Massive.com reading, compared by
# ``vendor_check.compare_row`` (its units, ADS division, split scaling and not-comparable rules), differ by at least this
# factor either way. PROPOSED, awaiting the operator's sign-off (2026-12-14). Massive.com is evidence, never the decider.
VENDOR_GAP = "vendor-gap"
VENDOR_GAP_FACTOR = Fraction(2)
ATTENTIONS: tuple[str, ...] = (MUST_SEE, NEEDS_READER, SETTLED, QUIET)


@dataclass(frozen=True)
class Finding:
    check: str
    severity: str
    detail: str
    # the measured gap, in percent of the other figure, for the findings that compare two counts
    # (``statement-disagrees``, ``statements-recheck-disagrees``); None when not measured. Read by ``must_see`` only:
    # never part of the finding's identity (equality, hash) or of ``material_key``.
    gap_pct: float | None = field(default=None, compare=False)


@dataclass(frozen=True)
class SplitSettlement:
    """The evidence that settles one ``split-listed-at-acceptance`` as pre-split (``split_continuity``): the count, an
    earlier stored count of the same company accepted before the split's first listing, and the split.
    """

    value: float
    prior_value: float
    prior_as_of: date
    prior_accepted: datetime
    split_effective: date
    split_label: str
    split_factor: Fraction
    # the second number (``settle_split_listed``): Massive.com's count, the count as compared (scaled to today and in
    # the vendor's units), the signed gap and the day read; None until the comparison agrees
    vendor_value: float | None = None
    vendor_stored: float | None = None
    vendor_gap_pct: float | None = None
    vendor_read_on: str | None = None

    def text(self) -> str:
        out = (
            f"settled as pre-split: {self.value:,.0f} against the earlier stored count {self.prior_value:,.0f} "
            f"(as of {self.prior_as_of.isoformat()}, accepted {_iso(self.prior_accepted)}, before the split was "
            f"listed) is x{float(Fraction(self.value) / Fraction(self.prior_value)):.3f}, while the "
            f"{self.split_label} split of {self.split_effective.isoformat()} moves a count by x"
            f"{float(1 / self.split_factor):g}"
        )
        if self.vendor_value is not None and self.vendor_stored is not None:
            out += (
                f"; and Massive.com's {self.vendor_value:,.0f} (read {self.vendor_read_on or 'on an unknown day'}) "
                f"agrees with the count as compared, {self.vendor_stored:,.0f} (gap {self.vendor_gap_pct or 0:+.2f}%)"
            )
        return out


@dataclass
class AuditRow:
    """One standing share count and what the audit found."""

    security_id: UUID
    ticker: str | None
    fact_id: UUID
    value: float
    valid_from: date
    source: str | None
    source_ref: str | None
    ratified_by: str | None
    ads_ratio: Any
    ads_ratio_status: str | None
    findings: list[Finding] = field(default_factory=list)
    # the filing that dates the value's publication (S13), else None
    filing_accession: str | None = None
    unaudited: list[str] = field(default_factory=list)
    # the steward check (steward-set values only): its class, today's extractor reading (``reading_summary``) and the
    # part of the material key the reading gives
    steward_check: str | None = None
    extractor: dict[str, Any] | None = None
    steward_key: str = ""
    # the closed ``kept`` audit flag that still covers this value (``kept_match``), else None
    kept: dict[str, Any] | None = None
    # the stored share basis and filing acceptance, for ``split-listed-at-acceptance`` (with the ADS ratio's own
    # stated change, which that rule exempts)
    count_basis_date: date | None = None
    filing_accepted: datetime | None = None
    ads_ratio_changes_on: date | None = None
    # the continuity test's evidence when it settles EVERY ``split-listed-at-acceptance`` of the row as pre-split
    # (``settle_split_listed``), else None. Must-see only: the finding, its severity and the key stay as they are.
    split_settled: list[SplitSettlement] | None = None
    # the comparison with the latest stored Massive.com reading (``vendor_summary``), None with no reading compared;
    # and, with a ``vendor-gap``, the vendor's count that the key carries (``vendor_gap``)
    vendor: dict[str, Any] | None = None
    vendor_key: str = ""

    @property
    def must_see(self) -> tuple[bool, str]:
        """``must_see(self)``: may the value shown be wrong, and why in plain words."""
        return must_see(self)

    @property
    def attention(self) -> str | None:
        """What a LOUD value is on top of its loudness (``ATTENTIONS``), None when it is not loud (``attention``)."""
        return attention(self)

    @property
    def _flagged(self) -> list[Finding]:
        return [f for f in self.findings if f.severity in (HIGH, NORMAL)]

    @property
    def reviewed(self) -> bool:
        """A STEWARD-set value the extractor confirms (or whose newer filing waits in the queue: ``STEWARD_QUIET``)
        and whose every other finding is structural (``STRUCTURAL``): listed in its own table, not LOUD. A HIGH
        finding or ``stale-18m`` keeps it loud; an unconfirmed or unchecked steward value keeps its structural
        findings loud; machine and carried values keep their loudness."""
        flagged = self._flagged
        return (
            ratifier_kind(self.ratified_by) == "steward"
            and self.steward_check in STEWARD_QUIET
            and bool(flagged)
            and all(f.check in STRUCTURAL and f.severity != HIGH for f in flagged)
        )

    @property
    def findings_loud(self) -> bool:
        """LOUD by its findings, before a steward's earlier keep is considered."""
        return bool(self._flagged) and not self.reviewed

    @property
    def loud(self) -> bool:
        return self.findings_loud and self.kept is None

    @property
    def high(self) -> bool:
        return any(f.severity == HIGH for f in self.findings)

    def _key_part(self, f: Finding) -> str:
        if f.check == STEWARD_CHECK:
            return self.steward_key
        if f.check == VENDOR_GAP:
            # Massive.com's count: a keep holds until the vendor's number changes
            return self.vendor_key
        return ""

    def material_key(self) -> str:
        """What a steward's keep covers (the module docstring): the loud checks, which of them are HIGH, the steward
        check's class with its reading, and a ``vendor-gap``'s Massive.com count. A row with neither a
        ``steward-check`` nor a ``vendor-gap`` keys exactly as before either existed. 12 hex characters.
        """
        items = sorted({(f.check, f.severity == HIGH, self._key_part(f)) for f in self._flagged})
        return hashlib.sha256(json.dumps(items).encode()).hexdigest()[:12]

    def note(self) -> str:
        """The flag note: ``Audit: [key <material_key>]`` then every LOUD finding, bounded to ``NOTE_MAX``."""
        parts = [f"{f.check}: {f.detail}" for f in self.findings if f.severity != INFO]
        text = f"{NOTE_PREFIX} [key {self.material_key()}] " + " | ".join(parts)
        return text if len(text) <= NOTE_MAX else text[: NOTE_MAX - 1] + "…"


def note_key(note: str | None) -> str | None:
    """The ``[key <hex>]`` an audit note opens with (``Audit: [key <hex>] ...``), None for a note with no key (a note
    from before the key, or not an audit note). The one reader of the key: ``kept_match`` and the stored run's
    kept check (``audit_artifact.open_must_see``) both go through it."""
    m = _KEY_RE.match(note or "")
    return m.group(1) if m is not None else None


def kept_match(row: AuditRow, note: str | None) -> bool:
    """Does a closed ``kept`` flag's note still cover ``row`` (same fact checked by the caller)? A keyed note: its key
    equals ``row.material_key()``. A note from before the key: its check names equal the row's loud check names (a
    row with a ``steward-check`` never matches one, since such notes had none)."""
    text = note or ""
    key = note_key(text)
    if key is not None:
        return key == row.material_key()
    if not text.startswith(NOTE_PREFIX) or any(f.check == STEWARD_CHECK for f in row._flagged):
        return False  # not an audit note; or a steward check, which every such note carries with its key
    checks = set()
    for part in text[len(NOTE_PREFIX) :].strip().split(" | "):
        pm = _LEGACY_PART_RE.match(part)
        if pm is not None:
            checks.add(pm.group(1))
    return bool(checks) and checks == {f.check for f in row._flagged}


# --- the pure checks -------------------------------------------------------------------------------------------------


def _bounds(text: str, offset: int, length: int, reach: int = 1280) -> tuple[int, int]:
    """The sentence around ``text[offset:offset + length]``: ``(start, end)``, looking back at most ``reach``."""
    ends = [m.end() for m in _SENTENCE_END_RE.finditer(text, max(0, offset - reach), offset)]
    start = ends[-1] if ends else max(0, offset - reach)
    nxt = _SENTENCE_END_RE.search(text, offset + length)
    return start, (nxt.end() if nxt else len(text))


def ratio_change_sentence(text: str) -> str | None:
    """The first sentence that changes the ADS ratio (the rule above ``_CHANGE_WORD_RE``), whitespace collapsed, or
    None."""
    for m in _CHANGE_WORD_RE.finditer(text):
        start, end = _bounds(text, m.start(), len(m.group(0)))
        if end - start > 2000:
            continue  # a run-on block (a table), not a sentence
        s = text[start:end]
        if not _DEPOSITARY_RE.search(s):
            continue
        if (_RATIO_WORD_RE.search(s) and _ANY_NUMBER_RE.search(s)) or _REPRESENTS_NUMBER_RE.search(
            s
        ):
            return re.sub(r"\s+", " ", s).strip()
    return None


def _sentence(text: str, offset: int, length: int, cap: int = 320) -> str:
    """The sentence around ``text[offset:offset + length]``, whitespace collapsed, at most ``cap`` characters."""
    start, end = _bounds(text, offset, length, reach=cap * 4)
    if end - start > cap * 2:  # a run-on "sentence" (a table): keep a window around the match
        start, end = max(start, offset - cap // 3), min(end, offset + length + cap // 2)
    s = re.sub(r"\s+", " ", text[start:end]).strip()
    return s if len(s) <= cap else s[: cap - 1] + "…"


def ads_one_findings(
    text: str | None, *, has_f6: bool, cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG
) -> Finding:
    """``ads-one-unproven`` for a value stored as ADS ratio 1 ``known``, over the CLEANED filing text (None: not
    cached, the finding stands without its evidence). HIGH on a fraction word, a ratio-change sentence, a
    parenthesized number other than 1 in the evidence, or a registration-table row as the only statement.
    """
    if text is None:
        return Finding(
            "ads-one-unproven", NORMAL, "ADS ratio 1 stored as known; the filing is not cached"
        )
    m = ann._COVER_INSTRUCTION_RE.search(text) or ann._COVER_INSTRUCTION_ALT_RE.search(text)
    cue = m.start() if m else len(text)
    # the statements the reader finds (W4's reading; its hits do not depend on the count's date)
    hits = ann._detect_ads_ratio(text, cue, has_f6, cfg, date.max).hits
    why: list[str] = []
    best = next((h for h in hits if h[2] is not None), hits[0] if hits else None)
    quote = _sentence(text, best[1], len(best[0])) if best else ""
    if best is not None:
        if _FRACTION_RE.search(best[0]) or _FRACTION_RE.search(quote):
            why.append("a fraction word")
        nums = {int(n.replace(",", "")) for n in _PAREN_INT_RE.findall(best[0])}
        if nums - {1}:
            why.append(f"parenthesized {', '.join(str(n) for n in sorted(nums - {1}))}")
    change = ratio_change_sentence(text)
    if change:
        cut = change if len(change) <= 320 else change[:319] + "…"
        why.append(f'a ratio-change sentence: "{cut}"')
    prose = [
        h
        for arm in (ann._ADS_ARM_A, ann._ADS_ARM_C, ann._ADS_ARM_D)
        for h in arm.finditer(text)
        if re.search(r"ADS|ADR|American [Dd]epositar", h.group(0))
        and not text[max(0, h.start() - 8) : h.start()].lower().endswith("from ")
    ]
    if hits and not prose:
        why.append("only a registration-table row states it")
    if not hits:
        detail = "ADS ratio 1 stored as known; no ratio statement found in the filing"
        return Finding("ads-one-unproven", HIGH, detail)
    detail = f'ADS ratio 1 stored as known; evidence: "{quote}"'
    if why:
        return Finding("ads-one-unproven", HIGH, f"{detail}; HIGH: {'; '.join(why)}")
    return Finding("ads-one-unproven", NORMAL, detail)


def cover_counts(text: str, cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG) -> list[float] | None:
    """The counts an annual cover prints after its instruction (the extractor's own regexes), or None when the
    instruction is not found."""
    m = ann._COVER_INSTRUCTION_RE.search(text) or ann._COVER_INSTRUCTION_ALT_RE.search(text)
    if m is None:
        return None
    segment = text[m.end() : m.end() + cfg.annual_cover_segment_chars]
    return [float(re.sub(r"[,\s]", "", n.group(0))) for n in ann._COUNT_RE.finditer(segment)]


def cover_prints(
    text: str, value: float, on: date, today: date, cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG
) -> bool:
    """Does the cited annual cover print ``value`` for the date ``on``? One count of a reading the cover dates to
    ``on``, or the classes of that reading summed; a sentence that states no date counts as the cover's own date (the
    period of report). BLRX: "as of March 8, 2026: 2,610,814,390" for a value stored at 2026-03-08. ``text`` is the
    cleaned filing; ``today`` bounds the dates read (``cover_dates.date_cover``'s filing date)."""
    m = ann._COVER_INSTRUCTION_RE.search(text) or ann._COVER_INSTRUCTION_ALT_RE.search(text)
    if m is None:
        return False
    segment = text[m.end() : m.end() + cfg.annual_cover_segment_chars]
    dating = cover_dates.date_cover(segment, today)
    groups = [r.values for r in dating.readings if r.asof == on]
    groups.append(tuple(c.value for c in dating.undated))
    return any(g and (value in g or sum(g) == value) for g in groups)


def _gap_pct(value: float, figure: float | None) -> float | None:
    """``value`` against ``figure``, signed, in percent of ``figure``; None with no figure (or a zero one)."""
    if figure is None or figure == 0:
        return None
    return (value - figure) / figure * 100


def _statements_figure(check: cs.CrossCheck) -> float | None:
    """The statements' outstanding count a stored cover sum is compared with: their total when they state the cover
    classes as one, else the sum of every class's outstanding figure when each class has one; None otherwise (the gap
    is not measured, and ``must_see`` treats an unmeasured gap as must-see)."""
    if check.total is not None:
        return check.total.value
    if check.pairs and all(p.outstanding is not None for p in check.pairs):
        return sum(p.outstanding.value for p in check.pairs if p.outstanding is not None)
    return None


def recheck_annual_cover(raw: str, value: float, on: date, source_ref: str) -> list[Finding]:
    """The statements check (``cover_statements``) run again over a STORED annual cover count, so the audit's dry run
    lists covers stored before the check existed, or before it read own-held shares (S38, S42, S43). PURE; it changes
    no value, it only finds. Run only when the stored value is the cover's own tagged count at its stored date:

    - ``statements-recheck-disagrees``: the statements' outstanding count differs and nothing in the filing explains
      the gap (``statements-disagree``);
    - ``own-shares-held``: the filing tags shares the company holds itself beside a cover equal to its issued count.

    Each finding quotes the check's note (both figures, the gap, the held counts)."""
    cover = cs.read_cover_classes(raw, on)
    if cover is None or sum(c.value for c in cover) != value:
        return []
    check = cs.cross_check(cover, cs.read_statement_counts(raw, on, source_ref))
    verdict = cs.decide(check, ())
    note = verdict.note if len(verdict.note) <= 600 else verdict.note[:599] + "…"
    out: list[Finding] = []
    if cs.STATEMENTS_DISAGREE in verdict.flags:
        out.append(
            Finding(
                "statements-recheck-disagrees",
                NORMAL,
                note,
                gap_pct=_gap_pct(value, _statements_figure(check)),
            )
        )
    if cs.OWN_SHARES_HELD in verdict.flags:
        out.append(Finding(cs.OWN_SHARES_HELD, NORMAL, note))
    return out


def statement_rows(
    companyfacts: Mapping[str, Any] | None, on: date
) -> list[tuple[str, float, float, bool]]:
    """The companyfacts statement share counts (``_STATEMENT_TAGS``) dated ``on``: ``(tag, value, precision,
    stated)``, the precision from ``statement_precision``; ``stated``: the row states its ``decimals`` (else the
    precision is read from the figure's trailing zeros, and ``statement_agrees`` bounds the gap)."""
    facts = (companyfacts or {}).get("facts", {})
    out: list[tuple[str, float, float, bool]] = []
    for ns, concept in _STATEMENT_TAGS:
        units = facts.get(ns, {}).get(concept, {}).get("units", {})
        for unit_rows in units.values():
            for r in unit_rows:
                if r.get("end") == on.isoformat() and r.get("val") is not None:
                    v = float(r["val"])
                    dec = r.get("decimals")
                    out.append((f"{ns}:{concept}", v, statement_precision(v, dec), dec is not None))
    return sorted(set(out))


def statement_precision(value: float, decimals: Any = None) -> float:
    """The place a statement figure is rounded at: ``10 ** -decimals`` when the row states a negative ``decimals``
    (zero, a positive one or ``INF`` is exact), else the extractor's own reading of a companyfacts row
    (``cover_statements.companyfacts_precision``: a whole figure ending in three or more zeros looks rounded at its
    last nonzero place, ARM's 1,064,000,000 at the million), else exact (1)."""
    if decimals is not None:
        try:
            d = int(decimals)
        except (TypeError, ValueError):
            return 1.0  # INF: exact
        return float(10**-d) if d < 0 else 1.0
    return cs.companyfacts_precision(value)


def statement_agrees(
    value: float, figure: float, precision: float, *, stated: bool = False
) -> bool:
    """Does ``value`` round to ``figure`` at the statement's precision? A gap inside the rounding is agreement.

    ``stated``: the precision is the row's own ``decimals``, so any gap inside it agrees. Otherwise the precision is
    read from the figure's trailing zeros, and the audit applies the extractor's rule for its auto-apply gate
    (``cover_statements.by_companyfacts``), never a looser one: ``value`` rounds half up to ``figure``
    (``cover_statements.rounds_to``) AND sits within ``CF_ROUNDED_MAX_GAP`` (0.1%) of it. An exact round figure is
    not rounding at its last nonzero place: 10,000,000 does not cover 14,900,000, nor 100,000,000 cover 150,000,000.
    """
    if precision <= 1:
        return value == figure
    if stated:
        return abs(value - figure) <= precision / 2
    return cs.rounds_to(value, figure, precision) and abs(
        value - figure
    ) <= cs.CF_ROUNDED_MAX_GAP * abs(figure)


def _is_otc_adr_shape(ticker: str | None, exchange: str | None) -> bool:
    t = (ticker or "").upper()
    ex = (exchange or "").upper()
    return len(t) == 5 and t.isalpha() and t.endswith("Y") and (not ex or ex.startswith("OTC"))


def audit_value(
    row: AuditRow,
    *,
    text: str | None,
    companyfacts: Mapping[str, Any] | None,
    companyfacts_known: bool,
    annual: bool,
    has_f6: bool,
    exchange: str | None,
    note: str | None,
    decision: str | None,
    has_candidate: bool,
    today: date,
    cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG,
    raw: str | None = None,
    splits: Sequence[ListedSplit] = (),
) -> list[Finding]:
    """Every check over one standing value. PURE: the caller reads the cache and the database. ``text`` is the
    CLEANED filing (None: not cached); ``raw`` the same document uncleaned, for the statements recheck
    (``recheck_annual_cover``); ``companyfacts_known``: companyfacts was read (a document or a cached 404;
    False: not cached); ``annual``: the cited filing is a 20-F or 40-F; ``decision``: the action of the standing
    steward decision that wrote this value (``approve`` / ``correct``), else None. A steward's correction differs
    from the cover by design, so ``value-not-in-passage`` is never raised on one, nor on a companyfacts winner the
    cited cover itself prints at the stored date (``cover_prints``)."""
    out: list[Finding] = []
    value = float(row.value)
    if row.ads_ratio_status == "known" and row.ads_ratio is not None and float(row.ads_ratio) == 1:
        out.append(ads_one_findings(text, has_f6=has_f6, cfg=cfg))
    if (
        row.source == ANNUAL_COVER_SOURCE
        and row.ads_ratio_status is None
        and _is_otc_adr_shape(row.ticker, exchange)
    ):
        out.append(
            Finding(
                "adr-suspected-1to1",
                NORMAL,
                f"HEURISTIC: {row.ticker} has an OTC ADR's shape (five letters ending in Y) and prices 1:1 with no "
                "ADS status",
            )
        )
    printed = cover_counts(text, cfg) if (text is not None and annual) else None
    if (
        printed is not None
        and len(printed) > 1
        and value == printed[0]
        and printed[0]
        != sum(printed[1:])  # the first is the total of the rest (HSAI): no class taken alone
    ):
        out.append(
            Finding(
                "first-of-multi-class",
                NORMAL,
                f"the value is the first of {len(printed)} counts the cover prints: "
                + ", ".join(f"{p:,.0f}" for p in printed),
            )
        )
    if note and any(s in note for s in _CLASS_SUM_NOTES):
        out.append(
            Finding(
                "class-sum-unweighted",
                NORMAL,
                "a sum of share classes, every class weighted 1 (its note says so)",
            )
        )
    if annual:
        if not companyfacts_known:
            pass  # UNAUDITED: the caller lists companyfacts as not cached
        else:
            rows = statement_rows(companyfacts, row.valid_from)
            if not rows:
                out.append(
                    Finding(
                        "no-statement-crosscheck",
                        NORMAL,
                        f"no companyfacts statement share count dated {row.valid_from.isoformat()}"
                        + ("" if companyfacts is not None else " (companyfacts has no document)"),
                    )
                )
            elif not any(statement_agrees(value, v, p, stated=s) for _, v, p, s in rows):
                tag, v, p, s = min(rows, key=lambda r: abs(r[1] - value))
                at = ""
                if p > 1:
                    # say WHICH test failed: a value that does not round half up to the figure (an exact half-unit
                    # tie rounds up, away from it) is not a gap past the 0.1% bound
                    why = ""  # a stated ``decimals``: the rounding is the row's own
                    if s:
                        pass
                    elif not cs.rounds_to(value, v, p):
                        why = " (read from its zeros; the value does not round half up to it)"
                    else:
                        why = (
                            " (read from its zeros; the value rounds to it but sits more than "
                            f"{cs.CF_ROUNDED_MAX_GAP:.1%} away, the extractor's bound)"
                        )
                    at = f", rounded at {p:,.0f}{why}"
                out.append(
                    Finding(
                        "statement-disagrees",
                        NORMAL,
                        f"{tag} {v:,.0f}{at} vs the value {value:,.0f} (gap {value - v:+,.0f})",
                        gap_pct=_gap_pct(value, v),
                    )
                )
    if annual and raw is not None and row.source == ANNUAL_COVER_SOURCE:
        out.extend(recheck_annual_cover(raw, value, row.valid_from, row.source_ref or ""))
    corrected = decision == "correct"
    if corrected:
        pass  # a correction is the steward's own figure: the cover not printing it is the point
    elif (
        annual
        and note
        and "companyfacts count" in note
        and _CF_CHOSEN_NOTE in note
        and not (text is not None and cover_prints(text, value, row.valid_from, today, cfg))
    ):
        out.append(
            Finding(
                "value-not-in-passage",
                NORMAL,
                "companyfacts' count was CHOSEN over the cover: the located passage does not show it",
            )
        )
    elif annual and printed is not None and value not in printed and sum(printed) != value:
        out.append(
            Finding(
                "value-not-in-passage",
                NORMAL,
                _COVER_PRINTS_PREFIX
                + (", ".join(f"{p:,.0f}" for p in printed) or "no count")
                + f", not {value:,.0f}",
            )
        )
    elif annual and text is not None and printed is None and row.source == ANNUAL_COVER_SOURCE:
        out.append(
            Finding(
                "value-not-in-passage",
                NORMAL,
                "the cover instruction is not found in the cited filing",
            )
        )
    listed = split_listed_at_acceptance(
        {
            "count_basis_date": row.count_basis_date,
            "ads_ratio_status": row.ads_ratio_status,
            "ads_ratio_changes_on": row.ads_ratio_changes_on,
        },
        row.valid_from,
        splits,
        row.filing_accepted,
    )
    if listed is not None:
        out.append(
            Finding(
                "split-listed-at-acceptance",
                HIGH,
                f"the count names no share basis, and a split listed on {listed.effective_date.isoformat()} falls "
                f"after its date ({row.valid_from.isoformat()}) and was already on the split list when its filing "
                f"was accepted ({_iso(row.filing_accepted)}): the count may be post-split, so the split may be applied "
                "twice. Fix the value stating the count basis",
            )
        )
    cited = accession_of(row.source_ref)
    if cited is not None and row.filing_accession and row.filing_accession != cited:
        out.append(
            Finding(
                SOURCE_REF_OTHER_FILING,
                INFO,
                f"the value cites filing {cited} (its source link) while its publication is dated by filing "
                f"{row.filing_accession}; an amendment does this legitimately (ALP, ZENA): read both",
            )
        )
    age = (today - row.valid_from).days
    if past_age_limit(row.valid_from, today, cfg.shares_max_age_days):
        out.append(
            Finding(
                "stale-18m",
                NORMAL,
                f"as of {row.valid_from.isoformat()}, {age} days before {today.isoformat()}",
            )
        )
    if ratifier_kind(row.ratified_by) == "carried" and decision is None and not has_candidate:
        out.append(
            Finding(
                "carried-v1",
                NORMAL,
                "a V1 value carried over: no steward decision and no candidate of its filing",
            )
        )
    if (
        ratifier_kind(row.ratified_by) == "machine"
        and row.source == QUARTERLY_COVER_SOURCE
        and note
        and note.startswith(_SINGLE_SOURCE_NOTE)
    ):
        out.append(
            Finding(
                "single-source-auto",
                INFO,
                "a periodic AUTO value from the companyfacts cover tag alone (no second source)",
            )
        )
    return out


def reading_summary(p: Any) -> dict[str, Any]:
    """Today's extractor reading of one company's share count (``p``: ``machine.plan``'s result), as the report and
    ``steward_check`` read it: the plan's kind and reason, and the fact's value, ADS fields, date, filing, flags and
    note (bounded)."""
    out: dict[str, Any] = {"kind": p.kind, "reason": p.reason, "fact": None}
    if p.fact is not None:
        d = _dump_fact(p.fact)
        note = d.get("note") or ""
        out["fact"] = _json_safe(
            {
                "value": d.get("value"),
                "ads_ratio": d.get("ads_ratio"),
                "ads_shares_per_ads": d.get("ads_shares_per_ads"),
                "ads_ratio_status": d.get("ads_ratio_status"),
                # 0229: ``steward_check`` compares the share basis and the ratio's read day too
                "ads_ratio_read_on": d.get("ads_ratio_read_on"),
                "count_basis_date": d.get("count_basis_date"),
                "event_date": d.get("event_date"),
                "source": d.get("source"),
                "source_ref": d.get("source_ref"),
                "flags": list(d.get("flags") or []),
                "note": (
                    note
                    if len(note) <= _EXTRACTOR_NOTE_MAX
                    else note[: _EXTRACTOR_NOTE_MAX - 1] + "…"
                ),
            }
        )
    return out


def _filing_text(accession: str | None, day: str | None) -> str:
    return " ".join(x for x in (f"dated {day}" if day else None, accession) if x) or "undated"


def _candidate_values(cand: Mapping[str, Any]) -> tuple | None:
    """A share-count candidate's figures as the compare reads a reading's (``verify.fact_values``: the count, its ADS
    divisor and its share basis), None with no count."""
    return fact_values("shares_outstanding", {**cand, "value": cand.get("shares")})


def _candidate_text(cand: Mapping[str, Any]) -> str:
    basis = _day_text(cand.get("count_basis_date"))
    return value_text("shares_outstanding", cand) + (f" on the basis of {basis}" if basis else "")


def _count_text(v: Any) -> str:
    try:
        return f"{float(v):,.0f}"
    except (TypeError, ValueError):
        return str(v)


def _divisor_text(d: Any) -> str:
    """An ADS divisor as ``verify._divisor`` gives it, in words."""
    if d is None:
        return "an ADS ratio marked known with no ratio on file"
    if isinstance(d, str):
        return f"the ADS ratio {d}"
    if float(d) == 1:
        return "no ADS ratio (1:1)"
    return f"ADS {float(d):g}:1"


def _what_differs(
    got: tuple, mine: tuple, got_read_on: str | None, mine_read_on: str | None
) -> str:
    """What differs between a reading and a steward value with the same count (``verify.fact_values``'s other terms,
    and the day the ratio was read)."""
    parts: list[str] = []
    if got[1] != mine[1]:
        parts.append(
            f"the ADS status or ratio differs: the extractor reads {_divisor_text(got[1])}, the steward's value "
            f"has {_divisor_text(mine[1])}"
        )
    if got[2] != mine[2]:
        parts.append(
            f"the share basis differs: the extractor reads {got[2] or 'none'}, the steward's value has "
            f"{mine[2] or 'none'}"
        )
    if not parts:
        parts.append(
            f"the day the ADS ratio was read differs: the extractor's {got_read_on or 'none'}, the steward's "
            f"{mine_read_on or 'none'}"
        )
    return "; ".join(parts)


def steward_check(
    steward: Mapping[str, Any],
    reading: Mapping[str, Any],
    *,
    pending: Mapping[str, Any] | None = None,
) -> tuple[str, Finding, str]:
    """Judge one STEWARD-set share count against today's extractor reading. PURE. ``steward`` is the shown fact
    (``shares``, ``valid_from``, ``source_ref`` and its ADS fields); ``reading`` is ``reading_summary``'s dict;
    ``pending`` the state's newer undecided candidate (``DerivedState.pending``), if any. Returns ``(class, finding,
    material part)`` (the module docstring): the finding is INFO for the quiet classes, NORMAL or HIGH (``DIFFERS``)
    for the loud ones; the material part is what a steward's keep covers (the class, the reading's filing and value,
    or its no-value reason)."""
    shares = float(steward["shares"])
    # 0229: the share basis moves the cap as much as the divisor (``verify.fact_values``); the day the ratio was read
    # is judged only when the steward's value records one (``verify.answer_equals``)
    mine = (shares, _divisor(steward), _day_text(steward.get("count_basis_date")))
    st_read_on = _day_text(steward.get("ads_ratio_read_on"))
    st_acc = accession_of(steward.get("source_ref"))
    st_day = _iso(steward.get("valid_from"))
    st_text = f"{value_text('shares_outstanding', steward)} ({_filing_text(st_acc, st_day)})"
    fact = reading.get("fact")
    got = fact_values("shares_outstanding", fact)
    flags = ", ".join((fact or {}).get("flags") or ()) or "none"
    note = (fact or {}).get("note") or ""
    tail = f"; the extractor's flags: {flags}" + (f"; its note: {note}" if note else "")
    if got is None:
        why = reading.get("reason") or "a reading with no value"
        detail = f"today's extractor reaches no value ({why}), so the steward's {st_text} is not confirmed{tail}"
        return UNCONFIRMED, Finding(STEWARD_CHECK, NORMAL, detail), f"{UNCONFIRMED}|none|{why}"
    r_acc = accession_of(fact.get("source_ref"))
    r_day = _iso(fact.get("event_date"))
    r_text = f"{value_text('shares_outstanding', fact)} ({_filing_text(r_acc, r_day)})"
    # the basis joins the key only when the reading has one, so a keep made before 0229 still covers its row
    material = f"{r_acc or r_day}|{got[0]!r}|{got[1]!r}" + (f"|{got[2]}" if got[2] else "")
    how = _same_filing(st_acc, st_day, r_acc, r_day) or (
        "event_date" if r_day and st_day and r_day == st_day else None
    )
    if how is not None:
        if got == mine and (
            st_read_on is None or _day_text(fact.get("ads_ratio_read_on")) == st_read_on
        ):
            if reading.get("kind") == "auto":
                detail = f"today's extractor reads the same {r_text} (matched by {how})"
                return CONFIRMED, Finding(STEWARD_CHECK, INFO, detail), f"{CONFIRMED}|{material}"
            detail = f"today's extractor reads the same {r_text} (matched by {how}) but still flags it{tail}"
            cls = CONFIRMED_FLAGGED
            return cls, Finding(STEWARD_CHECK, INFO, detail), f"{cls}|{material}"
        if got[0] == mine[0]:
            # the same count: say what differs instead of printing the same number twice
            r_read_on = _day_text(fact.get("ads_ratio_read_on"))
            what = _what_differs(got, mine, r_read_on, st_read_on)
            detail = (
                f"today's extractor reads the same count, {_count_text(got[0])}, from the same filing (matched by "
                f"{how}), but {what}{tail}"
            )
        else:
            detail = (
                f"today's extractor reads {r_text} from the same filing (matched by {how}); the steward's value "
                f"is {st_text}{tail}"
            )
        return DIFFERS, Finding(STEWARD_CHECK, HIGH, detail), f"{DIFFERS}|{material}"
    if r_day and st_day and r_day > st_day:
        same_filing = pending is not None and (
            _same_filing(
                accession_of(pending.get("source_ref")),
                _iso(pending.get("event_date")),
                r_acc,
                r_day,
            )
            is not None
        )
        # the queue shows the steward the pending candidate's own figures: it stands for this reading only when they
        # are the reading's (an OLDER reading of the same filing may hold another count, ADS ratio or basis)
        queued_values = _candidate_values(pending) if same_filing and pending is not None else None
        if same_filing and queued_values == got:
            detail = (
                f"today's extractor reads {r_text}, a newer filing than the steward's {st_text}; a candidate of "
                "that filing with the same figures awaits the steward"
            )
            cls = NEWER_IN_QUEUE
            return cls, Finding(STEWARD_CHECK, INFO, detail), f"{cls}|{material}"
        if same_filing:
            assert pending is not None
            detail = (
                f"today's extractor reads {r_text}, a newer filing than the steward's {st_text}; the candidate of "
                f"that filing in the steward's queue reads {_candidate_text(pending)}, not today's reading, so "
                f"the queue shows the steward another figure{tail}"
            )
        else:
            detail = (
                f"today's extractor reads {r_text}, a newer filing than the steward's {st_text}, and no candidate "
                f"of that filing awaits the steward{tail}"
            )
        return NEWER, Finding(STEWARD_CHECK, NORMAL, detail), f"{NEWER}|{material}"
    detail = (
        f"the steward's cited document is newer than what today's extractor reads: the steward's {st_text}; the "
        f"extractor's newest reading is {r_text}, so the steward's value is not confirmed{tail}"
    )
    return UNCONFIRMED, Finding(STEWARD_CHECK, NORMAL, detail), f"{UNCONFIRMED}|{material}"


# --- must see: which loud values may show a wrong number (the module docstring, "MUST SEE") --------------------------


def _instant(at: datetime | str) -> datetime:
    if isinstance(at, str):
        at = datetime.fromisoformat(at)
    return at if at.tzinfo is not None else at.replace(tzinfo=timezone.utc)


def _exact(v: Any) -> Fraction:
    return Fraction(Decimal(repr(v))) if isinstance(v, float) else Fraction(Decimal(str(v)))


def _recorded(p: Mapping[str, Any]) -> tuple:
    at = p.get("recorded_at")
    return (
        _instant(at) if at is not None else datetime.min.replace(tzinfo=timezone.utc),
        str(p.get("id") or ""),
    )


def _prior_order(p: Mapping[str, Any]) -> tuple:
    """The newest earlier count: its acceptance, its date, then the newest stored version (a tie goes to the later
    write, as the read path picks)."""
    return (_instant(p["filing_accepted"]), p.get("valid_from") or date.min, *_recorded(p))


def current_priors(
    versions: Iterable[Mapping[str, Any]], exclude_id: Any
) -> list[Mapping[str, Any]]:
    """The CURRENT version of each stored period (``valid_from``) of a company's share count, as the read path picks
    it: set-aside versions dropped, then the newest write of each date (``recorded_at``, then the id). The period
    whose current version is ``exclude_id`` (the value audited) is dropped, so a superseded version of the value
    itself is never an "earlier count". PURE."""
    newest: dict[Any, Mapping[str, Any]] = {}
    for v in versions:
        if v.get("set_aside"):
            continue
        day = v.get("valid_from")
        if day not in newest or _recorded(v) > _recorded(newest[day]):
            newest[day] = v
    return [v for v in newest.values() if v.get("id") != exclude_id]


def split_continuity(
    value: float, split: ListedSplit, priors: Sequence[Mapping[str, Any]]
) -> SplitSettlement | None:
    """Does an earlier stored count settle a count as PRE-split against ``split``? PURE. ``priors``: the company's
    other stored share counts (``shares``, ``valid_from``, ``filing_accepted``). Settled when the newest of them whose
    filing was accepted BEFORE the split's first listing (``ListedSplit.first_listed_at``) puts ``value`` within
    ``SPLIT_CONTINUITY_RATIO`` of it, and the split moves a count at least ``SPLIT_CONTINUITY_MIN_FACTOR`` times
    either way: a post-split count would sit that far off the earlier one. None (not settled) with no such earlier
    count, an unknown first listing, a smaller split, or a ratio outside the bounds. Audit loudness only: the writers'
    hold (``basis.split_listed_at_acceptance``) is not this rule's."""
    k = split.factor
    if 1 / SPLIT_CONTINUITY_MIN_FACTOR < k < SPLIT_CONTINUITY_MIN_FACTOR:
        return None
    if split.first_listed_at is None or not value:
        return None
    listed = _instant(split.first_listed_at)
    before = [
        p
        for p in priors
        if p.get("filing_accepted") is not None
        and p.get("shares")
        and float(p["shares"]) > 0
        and _instant(p["filing_accepted"]) < listed
    ]
    if not before:
        return None
    prior = max(before, key=_prior_order)
    ratio = _exact(value) / _exact(prior["shares"])
    lo, hi = SPLIT_CONTINUITY_RATIO
    if not lo <= ratio <= hi:
        return None
    return SplitSettlement(
        value=float(value),
        prior_value=float(prior["shares"]),
        prior_as_of=prior["valid_from"],
        prior_accepted=_instant(prior["filing_accepted"]),
        split_effective=split.effective_date,
        split_label=split.label,
        split_factor=k,
    )


def settle_split_listed(
    row: AuditRow,
    splits: Sequence[ListedSplit],
    priors: Sequence[Mapping[str, Any]],
    *,
    vendor: VendorCheck | None,
    reading: Mapping[str, Any] | None = None,
) -> list[SplitSettlement] | None:
    """The continuity test over EVERY split that raises ``split-listed-at-acceptance`` on ``row`` (each judged alone
    by the writers' own predicate), with a SECOND NUMBER: the evidence when each split is settled
    (``split_continuity``) AND the Massive.com comparison of the row (``vendor``, ``vendor_check.compare_row``'s
    answer, which scales the count by the listed splits as the cap does) ``agrees``. Else None. Continuity alone can
    be fooled (an offering of 4x and a 1-for-5 reverse split leave a post-split count at x0.8 of the earlier one), so
    no reading, a row not comparable (an unsettled basis, a reading taken before the split) or one that differs
    leaves the finding must-see. PURE."""
    if vendor is None or vendor.outcome != VENDOR_AGREES:
        return None
    values = {
        "count_basis_date": row.count_basis_date,
        "ads_ratio_status": row.ads_ratio_status,
        "ads_ratio_changes_on": row.ads_ratio_changes_on,
    }
    listed = [
        s
        for s in splits
        if split_listed_at_acceptance(values, row.valid_from, [s], row.filing_accepted) is not None
    ]
    if not listed:
        return None
    out = [split_continuity(row.value, s, priors) for s in listed]
    if not all(out):
        return None
    second = dict(
        vendor_value=None if vendor.vendor is None else float(vendor.vendor),
        vendor_stored=None if vendor.stored is None else float(vendor.stored),
        vendor_gap_pct=vendor.gap_pct,
        vendor_read_on=_day_text((reading or {}).get("read_on")),
    )
    return [replace(s, **second) for s in out if s is not None]


# plain words for a HIGH finding (``must_see``); a HIGH check not named here is named by its check
_HIGH_WORDS = {
    "ads-one-unproven": "the stored ADS ratio of 1 has evidence against it in the filing",
}


def must_see(row: AuditRow) -> tuple[bool, str]:
    """May the number shown be WRONG? PURE, over the row's flagged findings (HIGH, NORMAL); ``(must see, the reasons
    in plain words)``. Must see on any of:

    1. ``steward-check`` ``DIFFERS``: today's extractor reads other figures from the same filing;
    2. ``split-listed-at-acceptance`` not settled by an earlier count and Massive.com (``row.split_settled`` is None);
    3. any other HIGH finding;
    4. ``statement-disagrees`` / ``statements-recheck-disagrees`` with a gap over ``STATEMENT_GAP_MUST_SEE_PCT``
       (an unmeasured gap counts as over);
    5. ``vendor-gap``: Massive.com's count differs by ``VENDOR_GAP_FACTOR`` or more.

    Nothing here changes a severity, the loudness or ``material_key``."""
    reasons: list[str] = []
    for f in row._flagged:
        if f.check == STEWARD_CHECK:
            if row.steward_check == DIFFERS:
                reasons.append("today's extractor reads other figures from the same filing")
            elif f.severity == HIGH:
                reasons.append(f"a HIGH {f.check} finding")
        elif f.check == VENDOR_GAP:
            reasons.append(
                f"Massive.com's count differs by a factor of {_vendor_factor(f.gap_pct):,.1f}"
            )
        elif f.check == SPLIT_LISTED:
            if row.split_settled is None:
                reasons.append(
                    "a split was already listed when the filing was accepted, and an earlier count and "
                    "Massive.com do not both settle which side of it the count is on"
                )
        elif f.severity == HIGH:
            reasons.append(_HIGH_WORDS.get(f.check, f"a HIGH {f.check} finding"))
        elif f.check in _GAP_CHECKS:
            if f.gap_pct is None:
                reasons.append("the filing's statements disagree and the gap was not measured")
            elif abs(f.gap_pct) > STATEMENT_GAP_MUST_SEE_PCT:
                reasons.append(f"the filing's statements count is {f.gap_pct:+.1f}% off the value")
    reasons = list(dict.fromkeys(reasons))
    return bool(reasons), "; ".join(reasons)


def needs_reader(row: AuditRow) -> list[str]:
    """Why a value needs a person to read the filing: no machine evidence can confirm or contradict it. PURE; the
    reasons, in plain words (empty: none applies). ``attention`` lists it only when nothing is must-see.

    - a sum of share classes nobody checked against the filing's words: the steward check is ``UNCONFIRMED`` with no
      value reached and the row carries ``class-sum-unweighted``;
    - ``first-of-multi-class``: the value is one class of a cover that prints several;
    - ``value-not-in-passage`` in its printed-counts variant: the cover prints counts and neither one of them nor
      their sum is the value."""
    out: list[str] = []
    fact = (row.extractor or {}).get("fact")
    checks = {f.check: f for f in row._flagged}
    if (
        row.steward_check == UNCONFIRMED
        and fact_values("shares_outstanding", fact) is None
        and CLASS_SUM_UNWEIGHTED in checks
    ):
        out.append(
            "a class sum the extractor cannot weigh, never checked against the filing's words"
        )
    if FIRST_OF_MULTI_CLASS in checks:
        out.append("the value is one class of a cover that prints several")
    vnp = checks.get(VALUE_NOT_IN_PASSAGE)
    if vnp is not None and vnp.detail.startswith(_COVER_PRINTS_PREFIX):
        out.append("the cover prints counts, and neither one of them nor their sum is the value")
    return out


def attention(row: AuditRow) -> str | None:
    """What a LOUD value is, on top of its loudness: ``MUST_SEE`` (``must_see``), ``NEEDS_READER`` (no machine
    evidence can confirm or contradict it, ``needs_reader``), ``SETTLED`` (its split finding settled, nothing else
    must-see) or ``QUIET``. None when the value is not loud (quiet, reviewed or kept)."""
    if not row.loud:
        return None
    if must_see(row)[0]:
        return MUST_SEE
    if needs_reader(row):
        return NEEDS_READER
    if row.split_settled is not None and any(f.check == SPLIT_LISTED for f in row._flagged):
        return SETTLED
    return QUIET


def _vendor_factor(gap_pct: float | None) -> float:
    """The factor between the two counts from ``compare_row``'s signed gap (percent of the vendor's count)."""
    if gap_pct is None or gap_pct <= -100:
        return float("inf")
    r = 1 + gap_pct / 100
    return max(r, 1 / r)


def _n(x: Fraction | None) -> str:
    return "-" if x is None else f"{float(x):,.0f}"


def audit_vendor_check(
    state: DerivedState,
    splits: Sequence[ListedSplit],
    reading: Mapping[str, Any] | None,
    *,
    today: date,
    threshold_pct: float,
) -> VendorCheck | None:
    """The Massive.com comparison of the count the audit reads: ``vendor_check.compare`` over the state (the count the
    meters show, as the card and the steward's fold compare it). None when the Stale companies tab withholds the
    value: no count is shown, so no ``vendor-gap`` is raised on it and it is no second number. PURE.
    """
    if state.withheld:
        return None
    return compare(state, splits, reading, today=today, threshold_pct=threshold_pct)


def vendor_gap(check: VendorCheck, reading: Mapping[str, Any] | None) -> tuple[Finding, str] | None:
    """``vendor-gap`` from ``vendor_check.compare_row``'s answer (``check``) over the count shown and the latest stored
    reading: ``(finding, key part)`` when the outcome is ``differs`` and the two counts, in the vendor's units, are
    ``VENDOR_GAP_FACTOR`` or more apart either way; else None (agreement, a smaller gap, not comparable, no reading).
    PURE. The finding is NORMAL (must-see by its own rule) and carries ``compare_row``'s signed gap; the key part is
    the count as compared and the vendor's count (``stored|vendor``), so a keep re-raises when Massive.com's number
    changes or a split rescales the stored side. The detail states both counts in
    the same units and the factor, and says "differs from": the vendor can be the stale side."""
    if check.outcome != VENDOR_DIFFERS or not check.stored or not check.vendor:
        return None
    factor = max(check.stored / check.vendor, check.vendor / check.stored)
    if factor < VENDOR_GAP_FACTOR:
        return None
    ads_units = check.ads_divisor is not None and check.ads_divisor != 1
    units = "ADS" if ads_units else "shares"
    terms = []
    if ads_units:
        terms.append(f"divided by {float(check.ads_divisor):g} ordinary shares per ADS")
    if check.split_factor is not None and check.split_factor != 1:
        terms.append(f"divided by the split factor {float(check.split_factor):g}")
    conv = f" (the count on file, {_n(check.count)}, {' and '.join(terms)})" if terms else ""
    side = "below" if check.stored < check.vendor else "above"
    read_on = _day_text((reading or {}).get("read_on")) or "on an unknown day"
    detail = (
        f"the count shown, {_n(check.stored)} {units}{conv}, differs from Massive.com's {_n(check.vendor)} {units} "
        f"(read {read_on}) by a factor of {float(factor):,.1f}, {side} it; Massive.com is evidence, not the "
        "decider: read the filing"
    )
    return (
        Finding(VENDOR_GAP, NORMAL, detail, gap_pct=check.gap_pct),
        f"{check.stored}|{check.vendor}",
    )


def vendor_summary(
    check: VendorCheck | None, reading: Mapping[str, Any] | None, *, withheld: bool = False
) -> dict[str, Any] | None:
    """The comparison as the report's JSON carries it; None with no stored reading."""
    if reading is None:
        return None
    if check is None:
        why = "the Stale companies tab withholds this count" if withheld else "not compared"
        return {"outcome": None, "read_on": _day_text(reading.get("read_on")), "reason": why}
    return {
        "outcome": check.outcome,
        "read_on": _day_text(reading.get("read_on")),
        "shown_in_vendor_units": None if check.stored is None else float(check.stored),
        "vendor": None if check.vendor is None else float(check.vendor),
        "gap_pct": check.gap_pct,
        "kind": check.kind,
        "reason": check.reason,
    }


def attention_counts(rows: Iterable[AuditRow]) -> dict[str, int]:
    """The loud values split by ``attention``: ``must_see_values + quiet_values + needs_reader_values`` is the loud
    count;
    ``settled_values`` (a settled split finding) are counted inside ``quiet_values``."""
    by = Counter(attention(r) for r in rows)
    return {
        "must_see_values": by[MUST_SEE],
        "quiet_values": by[QUIET] + by[SETTLED],
        "settled_values": by[SETTLED],
        "needs_reader_values": by[NEEDS_READER],
    }


# --- the run (reads the database read-only and the cache) -----------------------------------------------------------


def _read_json(client: RecordingClient, key: str) -> tuple[dict | None, str | None]:
    """``(document, None)``; ``(None, None)`` for a cached 404; ``(None, reason)`` when not cached / unreadable."""
    try:
        return json.loads(client.get_text("", key)), None
    except CachedNotFound:
        return None, None
    except (CacheMiss, InvalidBody, ValueError) as exc:
        return None, f"{key} not cached" if isinstance(exc, CacheMiss) else f"{key} unreadable"


# ``cited-folder`` (``info``): the value's ``source_ref`` names the filing's folder and no document, so the audit read
# the filing's primary document (the first ``<DOCUMENT>`` of its complete submission, when it is one). Never loud.
CITED_FOLDER = "cited-folder"
# the largest complete submission (``forms/<accession>/<accession>.txt``) read to find a cited document in it, as a
# multiple of the steward's filing reader's bound on one document (``cached_filing.MAX_DOCUMENT_BYTES``, which the
# document itself still meets): a submission holds every document of the filing, exhibits and encoded graphics too
SUBMISSION_BOUND_MULTIPLE = 4


def _read_cited_document(
    client: RecordingClient, source_ref: str | None
) -> tuple[str | None, str | None, str | None]:
    """The document a value cites, from the cache only: ``(raw, unaudited reason, note)``; ``raw`` None means
    UNAUDITED and ``reason`` says why, ``note`` (else None) is the ``cited-folder`` detail.

    First ``forms/<accession>/<document>``, the key the document is cached under when it was fetched on its own. On a
    miss, the filing's complete submission ``forms/<accession>/<accession>.txt`` through the same cache-only client:
    split into its documents (``ingest.edgar.submission``), the one whose ``<FILENAME>`` is the cited name (exactly,
    else case-insensitively when only one document matches) is returned as if cached under its own name, so every
    check downstream runs unchanged. A ``source_ref`` that names the folder (its last segment is the accession, dashed
    or not) reads the submission's primary document, its first ``<DOCUMENT>``, and says so in ``note``; a first
    document with no file name, or typed ``EX-`` or ``GRAPHIC``, is not a primary document. When unsure, UNAUDITED,
    never a guess: a submission that does not hold the cited name, holds it more than once, or is incomplete (it does
    not end ``</SEC-DOCUMENT>``, its ``<DOCUMENT>`` blocks do not all close, or the chosen document's ``<TEXT>`` is
    not closed). The steward's filing reader's bounds hold
    (``cached_filing``): a document that is not text (``is_text``) or is over ``MAX_DOCUMENT_BYTES`` is not read, nor
    is a submission over ``SUBMISSION_BOUND_MULTIPLE`` times that."""
    from ingest.edgar import cached_filing
    from ingest.edgar.submission import submission_documents

    doc_max = cached_filing.MAX_DOCUMENT_BYTES
    sub_max = SUBMISSION_BOUND_MULTIPLE * doc_max
    key = doc_cache_key(source_ref)
    acc = accession_of(source_ref)
    if key is None or acc is None:
        return None, "the value cites no EDGAR filing document", None
    doc = key.rsplit("/", 1)[-1]
    folder = doc in (acc, acc.replace("-", ""))
    sub_key = f"forms/{acc}/{acc}.txt"
    if not folder:
        try:
            return client.get_text(source_ref or "", key), None, None
        except CacheMiss:
            if key == sub_key:
                return None, f"{key}: filing not in the cache", None
        except (InvalidBody, ValueError):  # a poisoned copy, or one that is not UTF-8
            return None, f"{key} unreadable", None
    path = client.cache_dir / sub_key
    if path.is_file() and path.stat().st_size > sub_max:
        return None, f"{key}: {sub_key} is over {sub_max:,} bytes, not read", None
    try:
        sub = client.get_text("", sub_key)
    except CacheMiss:
        if folder:
            return (
                None,
                f"{key}: the value cites the filing's folder and the filing is not in the cache",
                None,
            )
        return None, f"{key}: filing not in the cache (nor its complete submission {sub_key})", None
    except (InvalidBody, ValueError):
        return None, f"{sub_key} unreadable", None
    # a cut-off or malformed submission is never used: it ends ``</SEC-DOCUMENT>`` and opens and closes as many
    # ``<DOCUMENT>`` blocks (the splitter itself stays lenient for the split reader)
    incomplete = f"{sub_key} unreadable (incomplete submission)"
    if not sub.rstrip().endswith("</SEC-DOCUMENT>") or sub.count("<DOCUMENT>") != sub.count(
        "</DOCUMENT>"
    ):
        return None, incomplete, None
    parts = sub.split("<DOCUMENT>")[1:]  # one per document, in the splitter's order
    docs = submission_documents(sub) if parts else []
    if folder:
        if not docs:
            return (
                None,
                f"{key}: the value cites the filing's folder and {sub_key} holds no document",
                None,
            )
        at, found = 0, docs[0]  # the first DOCUMENT, unfiltered: never an exhibit read in its place
        kind = found.type.strip().upper()
        if not found.filename or kind.startswith("EX-") or kind == "GRAPHIC":
            why = (
                f"{key}: the value cites the filing's folder and the filing's primary document cannot be "
                f"identified (the first document of {sub_key} is {found.type or 'untyped'}, "
                f"{found.filename or 'with no file name'})"
            )
            return None, why, None
        note = (
            f"read the filing's primary document; the value cites the folder ({found.filename}, the first "
            f"document of {sub_key})"
        )
    else:
        # the exact name first; a case-insensitive match only when it is the one document of that name
        hits = [i for i, d in enumerate(docs) if d.filename == doc]
        if not hits:
            hits = [i for i, d in enumerate(docs) if d.filename.lower() == doc.lower()]
        if not hits:
            return None, f"{key}: the filing is cached but does not contain {doc}", None
        if len(hits) > 1:
            return None, f"{key}: the filing holds more than one document named {doc}", None
        at, found = hits[0], docs[hits[0]]
        note = None
    part = parts[at]
    if "<TEXT>" not in part or "</TEXT>" not in part.split("<TEXT>", 1)[1]:
        return None, incomplete, None
    if not cached_filing.is_text(found.filename):
        return None, f"{key}: {found.filename} in {sub_key} is not a text document, not read", None
    body = found.raw
    # inline XBRL sits in an ``<XBRL>`` wrapper inside ``<TEXT>``: the document as served on its own has none
    wrapped = re.fullmatch(r"\s*<XBRL>(.*)</XBRL>\s*", body, re.S)
    if wrapped is not None:
        body = wrapped.group(1)
    if len(body.encode("utf-8")) > doc_max:
        return (
            None,
            f"{key}: {found.filename} in {sub_key} is over {doc_max:,} bytes, not read",
            None,
        )
    return body.lstrip("\r\n"), None, note


def _form_of(subs: Mapping[str, Any] | None, accession: str | None) -> str | None:
    recent = ((subs or {}).get("filings") or {}).get("recent") or {}
    for acc, form in zip(recent.get("accessionNumber") or [], recent.get("form") or []):
        if acc == accession:
            return form
    return None


@dataclass
class AuditReport:
    today: date
    rows: list[AuditRow]
    database: str
    cache_dir: str
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def loud(self) -> list[AuditRow]:
        return sorted(
            (r for r in self.rows if r.loud),
            key=lambda r: (not r.high, r.ticker or "", str(r.security_id)),
        )


def audit(
    conn: psycopg.Connection,
    *,
    today: date,
    cache_dir: Path,
    tickers: Iterable[str] = (),
    cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG,
    extract: Callable[..., Any] | None = None,
) -> AuditReport:
    """Every share count shown on ``today`` (data tenant; ``tickers`` scopes it), audited, every steward-set one
    re-read by today's extractor (``extract``, a seam for tests; default this checkout's
    ``extract_with_annual_fallback``). Read-only: the caller passes a read-only connection; the cache is read through
    one cache-only ``RecordingClient``, whose ``live_fetches`` the report counts. The database reads end before the
    extraction loop."""
    from repositories import value_flag_repo

    extract = extract or _default_extract()
    _require_today_seam(extract)
    ids = list(repo.companies_with_platform_rows(conn))
    masters = repo.master_rows(conn, ids)
    want = {t.strip().upper() for t in tickers if t.strip()}
    if want:
        ids = [s for s in ids if (masters.get(s, {}).get("ticker") or "").upper() in want]
    states = read_states(conn, ids, "shares_outstanding", asof=today)
    shown = {sid: st.value for sid, st in states.items() if st.value is not None}
    decided = {
        d["fact_id"]: d["action"]
        for d in repo.closing_decisions_for_companies(conn, list(shown))
        if d["fact_id"] is not None and not d["undone"]
    }
    splits = live_splits_for(
        conn, list(shown)
    )  # the plan is settled against them, as the writer settles it
    # the latest stored Massive.com reading of each company (one query; never a request): ``vendor-gap``
    readings = vendor_share_repo.latest_readings(conn, list(shown))
    vendor_threshold = float(get_settings().vendor_share_check_threshold_pct)
    client = RecordingClient(cache_dir=cache_dir)
    rows: list[AuditRow] = []
    for sid, v in sorted(
        shown.items(), key=lambda kv: (masters.get(kv[0], {}).get("ticker") or "", str(kv[0]))
    ):
        m = masters.get(sid, {})
        row = AuditRow(
            security_id=sid,
            ticker=m.get("ticker"),
            fact_id=v["id"],
            value=float(v["shares"]),
            valid_from=v["valid_from"],
            source=v.get("source"),
            source_ref=v.get("source_ref"),
            ratified_by=v.get("ratified_by"),
            ads_ratio=ads.ratio_float(v),
            ads_ratio_status=v.get("ads_ratio_status"),
            filing_accession=v.get("filing_accession"),
            count_basis_date=v.get("count_basis_date"),
            filing_accepted=v.get("filing_accepted"),
            ads_ratio_changes_on=v.get("ads_ratio_changes_on"),
        )
        cik = m.get("cik")
        cik_n = int(cik) if cik and str(cik).strip().isdigit() else None
        text = None
        raw, why, cited_note = _read_cited_document(client, row.source_ref)
        if raw is None:
            row.unaudited.append(why or "the cited document was not read")
        else:
            text = clean_filing_text(raw)
        subs = cf = None
        cf_known = False
        if cik_n is None:
            row.unaudited.append("no CIK")
        else:
            subs, why = _read_json(client, f"submissions/CIK{cik_n:010d}.json")
            if why:
                row.unaudited.append(why)
            cf, why = _read_json(client, f"companyfacts/CIK{cik_n:010d}.json")
            cf_known = why is None
            if why:
                row.unaudited.append(why)
        form = _form_of(subs, accession_of(row.source_ref))
        annual = form in ("20-F", "40-F") or row.source == ANNUAL_COVER_SOURCE
        forms = ((subs or {}).get("filings") or {}).get("recent", {}).get("form") or []
        has_candidate = False
        if ratifier_kind(row.ratified_by) == "carried" and v["id"] not in decided:
            has_candidate = any(
                c.get("source_ref") == row.source_ref
                for c in repo.candidates_for(conn, sid, "shares_outstanding", limit=200)
            )
        row.findings = audit_value(
            row,
            text=text,
            companyfacts=cf,
            companyfacts_known=cf_known,
            annual=annual,
            has_f6=any(str(f).startswith("F-6") for f in forms),
            exchange=m.get("exchange"),
            note=v.get("note"),
            decision=decided.get(v["id"]),
            has_candidate=has_candidate,
            today=today,
            cfg=cfg,
            raw=raw,
            splits=splits.get(sid, []),
        )
        if cited_note is not None:
            row.findings.append(Finding(CITED_FOLDER, INFO, cited_note))
        reading = readings.get(sid)
        vcheck = audit_vendor_check(
            states[sid], splits.get(sid, []), reading, today=today, threshold_pct=vendor_threshold
        )
        row.vendor = vendor_summary(vcheck, reading, withheld=states[sid].withheld)
        gap = vendor_gap(vcheck, reading) if vcheck is not None else None
        if gap is not None:
            row.findings.append(gap[0])
            row.vendor_key = gap[1]
        if any(f.check == SPLIT_LISTED for f in row.findings):
            # the continuity test (must-see only): the CURRENT version of each other stored period, set-aside ones
            # excluded, and the Massive.com comparison as the second number
            priors = current_priors(repo.versions(conn, sid, "shares_outstanding"), row.fact_id)
            row.split_settled = settle_split_listed(
                row, splits.get(sid, []), priors, vendor=vcheck, reading=reading
            )
        rows.append(row)
    conn.rollback()

    # the steward check: today's extractor over every steward-set count (no database read inside the loop)
    started = time.monotonic()
    for row in rows:
        if ratifier_kind(row.ratified_by) != "steward":
            continue
        m = masters.get(row.security_id, {})
        cik = str(m.get("cik") or "").strip()
        why = None
        if not extractable(m):
            why = "an ETF: not extracted"
        elif not cik.isdigit():
            why = "no CIK"
        else:
            try:
                result = extract(client, cik, values_only=True, today=today)
                p = machine.plan(
                    result,
                    "shares_outstanding",
                    cache_dir=cache_dir,
                    cik=cik,
                    today=today,
                    splits=splits.get(row.security_id, []),
                )
            except Exception as exc:  # noqa: BLE001 — each company's fault is its own row, listed
                reason = error_reason(exc)
                why = (
                    reason
                    if isinstance(exc, CacheMiss)
                    else f"error:{type(exc).__name__} ({reason})"
                )
            else:
                row.extractor = reading_summary(p)
                st = states[row.security_id]
                row.steward_check, finding, row.steward_key = steward_check(
                    shown[row.security_id], row.extractor, pending=st.pending
                )
                row.findings.append(finding)
        if why is not None:
            row.steward_check = UNCHECKED
            row.unaudited.append(f"today's extractor: {why}")
    extract_s = time.monotonic() - started

    # kept after an audit: a closed ``kept`` audit flag on the CURRENT fact whose note still covers the row
    candidates = [r for r in rows if r.findings_loud]
    kept_rows = value_flag_repo.kept_with_note_prefix(
        conn, [r.fact_id for r in candidates], NOTE_PREFIX
    )
    conn.rollback()
    by_fact: dict[Any, list[dict]] = {}
    for k in kept_rows:
        by_fact.setdefault(k["seen_fact_id"], []).append(k)
    for r in candidates:
        hit = next((k for k in by_fact.get(r.fact_id, []) if kept_match(r, k.get("note"))), None)
        if hit is not None:
            r.kept = {
                "flag_id": str(hit["id"]),
                "closed_at": _iso(hit["closed_at"]),
                "closed_by": hit["closed_by"],
                "outcome_note": hit.get("outcome_note"),
            }

    counts = Counter(f.check for r in rows for f in r.findings)
    counts["values"] = len(rows)
    counts["loud_values"] = sum(r.loud for r in rows)
    counts["reviewed_values"] = sum(r.reviewed for r in rows)
    counts["unaudited_values"] = sum(bool(r.unaudited) for r in rows)
    counts["kept_values"] = sum(r.kept is not None for r in rows)
    counts["steward_values"] = sum(r.steward_check is not None for r in rows)
    for cls in STEWARD_CLASSES:
        counts[f"steward:{cls}"] = sum(r.steward_check == cls for r in rows)
    counts.update(attention_counts(rows))
    counts["extract_ms"] = round(extract_s * 1000)
    counts["live_fetches"] = client.live_fetches
    return AuditReport(
        today=today,
        rows=rows,
        database=f"{conn.info.dbname}@{conn.info.host}",
        cache_dir=str(cache_dir),
        counts=dict(counts),
    )


# --- the report -----------------------------------------------------------------------------------------------------


def _cell(x: Any) -> str:
    return str(x if x not in (None, "") else "-").replace("|", "/").replace("\n", " ")


def _value_text(r: AuditRow) -> str:
    if r.ads_ratio_status == "known":
        ads_text = f" (ADS {r.ads_ratio}:1)"
    elif r.ads_ratio_status == "unread":
        ads_text = " (ADS unread)"
    elif r.ads_ratio_status == "terminated":
        ads_text = " (ADR terminated)"
    else:
        ads_text = ""
    return f"{r.value:,.0f}{ads_text}"


def _reading_text(r: AuditRow) -> str:
    """Today's extractor reading of a steward value, for the report."""
    if r.extractor is None:
        return "-"
    fact = r.extractor.get("fact")
    if fact_values("shares_outstanding", fact) is None:
        return f"no value ({r.extractor.get('reason') or 'a reading with no value'})"
    where = _filing_text(accession_of(fact.get("source_ref")), fact.get("event_date"))
    return f"{value_text('shares_outstanding', fact)} ({where}; planned {r.extractor['kind']})"


def _extractor_flags(r: AuditRow) -> str:
    fact = (r.extractor or {}).get("fact") or {}
    return ", ".join(fact.get("flags") or ()) or "none"


def _found(r: AuditRow) -> str:
    return "; ".join(f"{f.check}: {f.detail}" for f in r.findings if f.severity != INFO)


def _table(lines: list[str], title: str, head: list[str], body: list[list[Any]]) -> None:
    lines += [
        "",
        f"## {title} ({len(body)})",
        "",
        "| " + " | ".join(head) + " |",
        "|" + "---|" * len(head),
    ]
    lines += ["| " + " | ".join(_cell(x) for x in cells) + " |" for cells in body]
    if not body:
        lines.append("| none" + " |" * len(head))


# the report's totals, never listed among the findings
_TOTALS = frozenset(
    {
        "values",
        "loud_values",
        "reviewed_values",
        "unaudited_values",
        "kept_values",
        "steward_values",
        "extract_ms",
        "live_fetches",
        "must_see_values",
        "quiet_values",
        "settled_values",
        "needs_reader_values",
    }
)


def _by_attention(rep: AuditReport, which: str) -> list[AuditRow]:
    return [r for r in rep.loud if r.attention == which]


def _settled_text(r: AuditRow) -> str:
    return " | ".join(s.text() for s in r.split_settled or ())


def render_markdown(rep: AuditReport) -> str:
    c = rep.counts
    checks = sorted(k for k in c if k not in _TOTALS and not k.startswith("steward:"))
    lines = [
        f"# Verify audit: standing share counts on {rep.today.isoformat()}",
        "",
        f"- database: {rep.database}",
        f"- cache: {rep.cache_dir}",
        f"- values audited: {c.get('values', 0):,}; LOUD: {c.get('loud_values', 0):,}; confirmed by the extractor "
        f"with structural findings only: {c.get('reviewed_values', 0):,}; kept after an audit: "
        f"{c.get('kept_values', 0):,}; UNAUDITED (could not be read): {c.get('unaudited_values', 0):,}",
        f"- of the LOUD: MUST SEE (may show a wrong number): {c.get('must_see_values', 0):,}; quiet: "
        f"{c.get('quiet_values', 0):,} (of which a split settled as pre-split: {c.get('settled_values', 0):,}); "
        f"needs a reader (no machine evidence either way): {c.get('needs_reader_values', 0):,}",
        f"- steward check: {c.get('steward_values', 0):,} steward-set values re-read by today's extractor in "
        f"{c.get('extract_ms', 0) / 1000:,.1f} s: "
        + ", ".join(f"{cls} {c.get(f'steward:{cls}', 0):,}" for cls in STEWARD_CLASSES),
        f"- single-source-auto (not loud; in the CSV): {c.get('single-source-auto', 0):,}",
        f"- {SOURCE_REF_OTHER_FILING} (not loud; in the CSV): {c.get(SOURCE_REF_OTHER_FILING, 0):,}",
        f"- live SEC fetches: {c.get('live_fetches', 0)}",
        "- findings: " + (", ".join(f"{k} {c[k]:,}" for k in checks) or "none"),
    ]
    _table(
        lines,
        "MUST SEE: the shown number may be wrong",
        ["severity", "ticker", "value", "as of", "set by", "why", "findings"],
        [
            ["HIGH" if r.high else "normal", r.ticker, _value_text(r), r.valid_from.isoformat(), r.ratified_by,
             r.must_see[1], _found(r)]
            for r in _by_attention(rep, MUST_SEE)
        ],
    )  # fmt: skip
    _table(
        lines,
        "Needs a reader: values no machine evidence can confirm or contradict",
        ["ticker", "value", "as of", "set by", "why", "extractor reads", "findings"],
        [
            [r.ticker, _value_text(r), r.valid_from.isoformat(), r.ratified_by, "; ".join(needs_reader(r)),
             _reading_text(r), _found(r)]
            for r in _by_attention(rep, NEEDS_READER)
        ],
    )  # fmt: skip
    _table(
        lines,
        "Quiet: a split settled as pre-split by an earlier count and Massive.com",
        ["ticker", "value", "as of", "set by", "evidence", "findings"],
        [
            [r.ticker, _value_text(r), r.valid_from.isoformat(), r.ratified_by, _settled_text(r), _found(r)]
            for r in _by_attention(rep, SETTLED)
        ],
    )  # fmt: skip
    _table(
        lines,
        "Quiet: loud, nothing that may mean a wrong number",
        ["ticker", "value", "as of", "set by", "findings"],
        [
            [r.ticker, _value_text(r), r.valid_from.isoformat(), r.ratified_by, _found(r)]
            for r in _by_attention(rep, QUIET)
        ],
    )  # fmt: skip
    not_confirmed = sorted(
        (r for r in rep.rows if r.steward_check in (DIFFERS, UNCONFIRMED, NEWER)),
        key=lambda r: (STEWARD_CLASSES.index(r.steward_check or DIFFERS), r.ticker or ""),
    )
    _table(
        lines,
        "Steward values today's extractor does not confirm (each also LOUD unless kept)",
        ["class", "ticker", "steward value", "as of", "set by", "extractor reads", "extractor flags", "kept"],
        [
            [r.steward_check, r.ticker, _value_text(r), r.valid_from.isoformat(), r.ratified_by, _reading_text(r),
             _extractor_flags(r), "kept after an audit" if r.kept else ""]
            for r in not_confirmed
        ],
    )  # fmt: skip
    _table(
        lines,
        "Confirmed by the extractor, which still flags it",
        ["ticker", "value", "as of", "set by", "extractor reads", "extractor flags"],
        [
            [r.ticker, _value_text(r), r.valid_from.isoformat(), r.ratified_by, _reading_text(r),
             _extractor_flags(r)]
            for r in rep.rows
            if r.steward_check == CONFIRMED_FLAGGED
        ],
    )  # fmt: skip
    _table(
        lines,
        "Newer filing, already in the steward's queue",
        ["ticker", "steward value", "as of", "set by", "extractor reads", "extractor flags"],
        [
            [r.ticker, _value_text(r), r.valid_from.isoformat(), r.ratified_by, _reading_text(r),
             _extractor_flags(r)]
            for r in rep.rows
            if r.steward_check == NEWER_IN_QUEUE
        ],
    )  # fmt: skip
    _table(
        lines,
        "Confirmed by the extractor; structural findings",
        ["ticker", "value", "as of", "set by", "findings"],
        [
            [r.ticker, _value_text(r), r.valid_from.isoformat(), r.ratified_by, _found(r)]
            for r in rep.rows
            if r.reviewed
        ],
    )
    _table(
        lines,
        "Kept after an audit (raised again only when the value or a finding changes)",
        ["ticker", "value", "as of", "kept by", "closed", "steward's note", "findings"],
        [
            [r.ticker, _value_text(r), r.valid_from.isoformat(), r.kept["closed_by"], r.kept["closed_at"],
             r.kept["outcome_note"], _found(r)]
            for r in rep.rows
            if r.kept is not None
        ],
    )  # fmt: skip
    un = [r for r in rep.rows if r.unaudited]
    lines += ["", f"## UNAUDITED ({len(un)})", ""]
    lines += [f"- {r.ticker}: {'; '.join(r.unaudited)}" for r in un] or ["- none"]
    return "\n".join(lines) + "\n"


def render_csv(rep: AuditReport) -> str:
    import csv
    import io

    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(
        [
            "ticker",
            "security_id",
            "fact_id",
            "value",
            "ads_ratio",
            "ads_ratio_status",
            "as_of",
            "source",
            "set_by",
            "loud",
            "severity",
            "checks",
            "findings",
            "unaudited",
            "source_ref",
            "steward_check",
            "extractor_kind",
            "extractor_value",
            "extractor_filing",
            "extractor_flags",
            "kept_after_audit",
            "attention",
            "must_see_reason",
            "needs_reader_reason",
            "split_settled",
        ]
    )
    for r in rep.rows:
        fact = (r.extractor or {}).get("fact") or {}
        w.writerow(
            [
                r.ticker,
                r.security_id,
                r.fact_id,
                f"{r.value:.0f}",
                r.ads_ratio if r.ads_ratio is not None else "",
                r.ads_ratio_status or "",
                r.valid_from.isoformat(),
                r.source or "",
                r.ratified_by or "",
                "yes" if r.loud else "",
                (
                    "kept"
                    if r.kept is not None
                    else (
                        "high"
                        if r.high
                        else (
                            "normal"
                            if r.loud
                            else ("reviewed" if r.reviewed else ("info" if r.findings else ""))
                        )
                    )
                ),
                ";".join(f.check for f in r.findings),
                " | ".join(f"{f.check}: {f.detail}" for f in r.findings),
                "; ".join(r.unaudited),
                r.source_ref or "",
                r.steward_check or "",
                (r.extractor or {}).get("kind") or "",
                value_text("shares_outstanding", fact) if fact.get("value") is not None else "",
                (
                    _filing_text(accession_of(fact.get("source_ref")), fact.get("event_date"))
                    if fact
                    else ""
                ),
                ",".join(fact.get("flags") or ()),
                (r.kept or {}).get("closed_at") or "",
                r.attention or "",
                r.must_see[1],
                "; ".join(needs_reader(r)),
                _settled_text(r),
            ]
        )
    return buf.getvalue()


def to_json(rep: AuditReport) -> dict[str, Any]:
    return {
        "kind": "verify-audit",
        "today": rep.today.isoformat(),
        "database": rep.database,
        "cache_dir": rep.cache_dir,
        "counts": rep.counts,
        "rows": [
            {
                "ticker": r.ticker,
                "security_id": str(r.security_id),
                "fact_id": str(r.fact_id),
                "value": r.value,
                "ads_ratio": float(r.ads_ratio) if r.ads_ratio is not None else None,
                "ads_ratio_status": r.ads_ratio_status,
                "as_of": r.valid_from.isoformat(),
                "source": r.source,
                "source_ref": r.source_ref,
                "set_by": r.ratified_by,
                "loud": r.loud,
                "reviewed": r.reviewed,
                "high": r.high,
                "findings": [f.__dict__ for f in r.findings],
                "unaudited": r.unaudited,
                "steward_check": r.steward_check,
                "extractor": r.extractor,
                "kept": r.kept,
                "material_key": r.material_key() if r.findings_loud else None,
                "attention": r.attention,
                "vendor": r.vendor,
                "must_see": r.must_see[0],
                "must_see_reason": r.must_see[1] or None,
                "needs_reader": needs_reader(r),
                "split_settled": (
                    [
                        _json_safe(
                            s.__dict__ | {"split_factor": str(s.split_factor), "text": s.text()}
                        )
                        for s in r.split_settled
                    ]
                    if r.split_settled is not None
                    else None
                ),
            }
            for r in rep.rows
        ],
    }


# --- apply: one flag per LOUD value ----------------------------------------------------------------------------------


# Why ``apply_flags`` skipped a company (the CLI prints each one).
SKIP_USER_FLAG = "an open flag from a user"
SKIP_FINDING = "an open audit finding"


@dataclass
class ApplyResult:
    raised: list[str] = field(default_factory=list)
    # (the company, why): an open flag from a user, or an open audit finding on the value shown, already on its
    # share count
    skipped_open: list[tuple[str, str]] = field(default_factory=list)
    skipped_changed: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class RaiseTarget:
    """One finding to raise: the company (``label`` names it in the output), the fact the audit read (``fact_id``:
    the finding is raised only while that fact is shown) and the note (``AuditRow.note``: ``Audit: [key ...]`` and
    its findings). Built from a live report (``apply_flags``) or from a stored run (``audit_artifact.targets``).
    """

    label: str
    security_id: UUID
    fact_id: UUID
    note: str


def report_targets(rep: AuditReport, *, must_see_only: bool = False) -> list[RaiseTarget]:
    """The LOUD values of a report as targets (only the MUST SEE ones with ``must_see_only``)."""
    return [
        RaiseTarget(
            label=f"{r.ticker} ({r.security_id})" if r.ticker else str(r.security_id),
            security_id=r.security_id,
            fact_id=r.fact_id,
            note=r.note(),
        )
        for r in rep.loud
        if not must_see_only or r.attention == MUST_SEE
    ]


def _apply_blocked(conn: psycopg.Connection, security_id: UUID) -> str | None:
    """Why the audit raises no finding on the company's share count (``SKIP_USER_FLAG`` / ``SKIP_FINDING``), or
    None when nothing blocks it: an open user's flag on the share count blocks, as before; an open audit finding
    blocks only when it is on the value shown today."""
    from platform_values import flags

    users = flags.open_by_company(conn, [security_id]).get(security_id)
    if users is not None and users.user is not None and users.user.shares > 0:
        return SKIP_USER_FLAG
    found = flags.audit_findings_by_company(conn, [security_id]).get(security_id)
    if found is not None and found.current is not None and found.current.shares > 0:
        return SKIP_FINDING
    return None


def apply_flags(
    connect_fn: Callable[[], psycopg.Connection],
    rep: AuditReport,
    *,
    steward_user_id: UUID,
    should_stop: Callable[[], str | None] = lambda: None,
    must_see_only: bool = False,
) -> tuple[ApplyResult, str | None]:
    """One audit finding per LOUD value (only the MUST SEE ones with ``must_see_only``, as the Admin button
    raises), as ``steward_user_id`` (see the module docstring), one commit each, on a connection of its own
    (``raise_targets``). ``(result, the stop reason)``."""
    conn = connect_fn()
    try:
        return raise_targets(
            conn,
            report_targets(rep, must_see_only=must_see_only),
            steward_user_id=steward_user_id,
            should_stop=should_stop,
        )
    finally:
        conn.close()


def raise_targets(
    conn: psycopg.Connection,
    targets: Sequence[RaiseTarget],
    *,
    steward_user_id: UUID,
    should_stop: Callable[[], str | None] = lambda: None,
) -> tuple[ApplyResult, str | None]:
    """One audit finding per target, as ``steward_user_id``, one commit each on ``conn`` (the caller's; left open).
    ``should_stop`` (the nightly window, a pass) is checked before each flag; ``(result, the stop reason)``.

    What blocks a new finding on a company's share count: an open flag from a USER (a user's report is never
    buried or duplicated), or an open audit finding on the value shown TODAY. An open audit finding on a value since
    replaced (``flags.audit_findings_by_company``) does not, even the running steward's own: one open finding per
    fact (0241), so the new one opens beside it and the old one stays open. A target whose fact is no longer the one
    shown is skipped (``skipped_changed``): nothing is written for it.
    """
    from platform_values import flags

    res = ApplyResult()
    try:
        for t in targets:
            why = should_stop()
            if why is not None:
                conn.rollback()
                return res, why
            conn.rollback()
            # the audit's raise lock on the company's share count, whoever raises (two stewards at once open one
            # finding, never two), then what blocks a finding is read again UNDER it: a finding the other steward
            # committed while this one waited is seen now
            flags.lock_audit_value(conn, t.security_id, "shares_outstanding")
            skip = _apply_blocked(conn, t.security_id)
            if skip is not None:
                res.skipped_open.append((t.label, skip))
                conn.rollback()
                continue
            try:
                raised = flags.raise_audit_finding(
                    conn,
                    steward_user_id=steward_user_id,
                    security_id=t.security_id,
                    value_type="shares_outstanding",
                    note=t.note,
                )
            except flags.FlagConflict:  # a finding on the value shown, raised since the check above
                conn.rollback()
                res.skipped_open.append((t.label, SKIP_FINDING))
                continue
            if raised.flag.get("seen_fact_id") != t.fact_id:
                conn.rollback()  # the value changed since the audit read it: nothing written
                res.skipped_changed.append(t.label)
                continue
            conn.commit()
            res.raised.append(t.label)
    except BaseException:
        conn.rollback()
        raise
    return res, None


__all__ = [
    "ATTENTIONS",
    "CONFIRMED",
    "CONFIRMED_FLAGGED",
    "DIFFERS",
    "HIGH",
    "INFO",
    "MUST_SEE",
    "NEEDS_READER",
    "NEWER",
    "NEWER_IN_QUEUE",
    "NORMAL",
    "NOTE_PREFIX",
    "QUIET",
    "RaiseTarget",
    "SETTLED",
    "SKIP_FINDING",
    "SKIP_USER_FLAG",
    "SPLIT_CONTINUITY_MIN_FACTOR",
    "SPLIT_CONTINUITY_RATIO",
    "STATEMENT_GAP_MUST_SEE_PCT",
    "STEWARD_CHECK",
    "STEWARD_CLASSES",
    "UNCHECKED",
    "UNCONFIRMED",
    "VENDOR_GAP",
    "VENDOR_GAP_FACTOR",
    "ApplyResult",
    "AuditReport",
    "AuditRow",
    "Finding",
    "SplitSettlement",
    "ads_one_findings",
    "apply_flags",
    "attention",
    "attention_counts",
    "audit",
    "audit_vendor_check",
    "current_priors",
    "audit_value",
    "cover_counts",
    "kept_match",
    "must_see",
    "needs_reader",
    "note_key",
    "raise_targets",
    "reading_summary",
    "render_csv",
    "render_markdown",
    "report_targets",
    "settle_split_listed",
    "split_continuity",
    "statement_rows",
    "steward_check",
    "to_json",
    "vendor_gap",
    "vendor_summary",
]
