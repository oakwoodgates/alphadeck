"""The steward's PLATFORM VALUES routes (V2 W2c, ``docs/PLATFORM_VALUES.md``): a company's share count and cash/burn,
one value per company for everyone, read and decided by the steward.

- ``GET  /admin/platform-values/awaiting`` — the flagged candidates waiting for the steward, newest first;
- ``GET  /admin/platform-values/queue`` — the same, one row per company, with its card count, in queue order;
- ``GET  /admin/platform-values/coverage`` — Fact Coverage: every company on a live card, with the state of each
  of its two values (a read of where the shared facts stand, not a queue);
- ``GET  /admin/platform-values/vendor-disagrees`` — the companies whose share count shown differs from the
  vendor's latest stored reading (steward evidence; computed on each read, nothing written);
- ``GET  /admin/platform-values/{security_id}`` — the company's two values: state, versions, candidates, decisions;
- ``POST /admin/platform-values/candidates/{candidate_id}/approve`` — apply a flagged candidate's own value;
- ``POST /admin/platform-values/{security_id}/correct`` — set the value by hand, citing the filing;
- ``POST /admin/platform-values/candidates/{candidate_id}/dismiss`` — close a candidate with a reason;
- ``POST /admin/platform-values/decisions/{decision_id}/undo`` — undo an approve, correct or dismiss;
- ``POST /admin/platform-values/{security_id}/pin`` and ``/unpin`` — review every future filing value by hand;
- ``POST /admin/platform-values/{security_id}/extract`` — extract now: read the company's latest filings (W4d);
- ``POST /admin/platform-values/flags/{flag_id}/close`` — close a user's flag as fixed (naming the decision) or kept
  (with a note the user reads) (W5c);
- ``POST /admin/platform-values/flags/{flag_id}/reopen`` — the inverse of a close: a new open flag naming it (W5c).

The company read carries the company's users' flags (open ones, and a page of closed ones), each with the flagging
user's email (decision B4 (a)); the queue lists a company with an open user flag even when no candidate waits, with
the number of open flags only.

Every write answers the company's new state. The writes are ``platform_values.steward``'s (the company write lock,
the correction rule, append-only rows, the steward's email); this router only maps its errors to the error
contract (``app.errors``: a fixed sentence and a reference; the steward also sees the detail, which names the date
and filing that block a refused value).

Steward only (mounted with ``require_super_admin`` in ``app/main.py``). It acts on the DATA tenant, never on the
caller's workspace (``tests/app/test_workspace_isolation.py`` greps this file for the workspace dependency). Request models
carry the bounded types of ``domain/text_types.py``; response models carry no limits.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Annotated, Any, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Body, Depends, Query
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field, ValidationError

from app.auth import CurrentUser, require_super_admin
from app.deps import get_conn, get_platform_sec_client
from app.errors import (
    PLATFORM_VALUE_FUND,
    PLATFORM_VALUE_NO_CIK,
    PLATFORM_VALUE_NOT_FOUND,
    PLATFORM_VALUE_SENTENCES,
    VALUE_FLAG_NOT_FOUND,
    VALUE_FLAG_SENTENCES,
    fail,
)
from app.routers.workbench import COMPANY_BUSY
from db.write_lock import CompanyLockBusy
from domain import ads
from domain.burn_pace import stored_pace
from domain.cash_currency import currency_symbol
from domain.extraction import LocatedPassage
from domain.links import HttpUrlOut
from domain.market_cap import CapTier
from domain.market_time import market_today, market_tz
from domain.platform_values import FACT_TYPES, DerivedState, ValueState
from domain.scopes import DATA_TENANT_ID
from domain.security import Security
from domain.settings import get_settings
from domain.splits import ratio_label
from domain.text_types import (
    AdsRatio,
    BurnDays,
    CurrencyCode,
    Money,
    MoneyPart,
    Prose,
    RequestDate,
    Shares,
    UrlText,
)
from ingest.edgar.client import EdgarClient
from platform_values import audit_artifact, extraction, flags, state, steward, vendor_evidence
from platform_values.cards import CardCount, card_counts, live_card_counts
from platform_values.machine import MachineOutcome
from platform_values.market_cap import CapCell, live_caps
from platform_values.steward import (
    PlatformValueConflict,
    PlatformValueInvalid,
    StewardOutcome,
)
from repositories import platform_extraction_repo as extraction_repo
from repositories import platform_value_repo as repo
from repositories import split_repo, value_flag_repo
from securities import master

_log = logging.getLogger("alphadeck.platform_values")

router = APIRouter(prefix="/admin/platform-values", tags=["admin"])

FactTypeIn = Literal["shares_outstanding", "cash_burn"]
AWAITING_LIMIT_MAX = 500
QUEUE_LIMIT_DEFAULT = 50
QUEUE_LIMIT_MAX = 200
QUEUE_OFFSET_MAX = 100_000
NO_CARDS = CardCount(cards=0, pen_only=False)
QueueSection = Literal[
    "all",
    "facts",
    "user_flags",
    "audit_findings",
    "superseded_findings",
    "cash_burn",
    "shares_outstanding",
]
QueueSort = Literal["cards", "ticker", "name", "waiting", "size"]
QueueOrder = Literal["asc", "desc"]
# the size groups of the queue (display only, never a call input: invariant 4): ``small_caps`` nano, micro, small
# and every company whose cap is unknown (nothing unknown is folded away: recall over tidiness), ``rest`` mid and
# large
QueueSizeGroup = Literal["all", "small_caps", "rest"]
_REST_TIERS = frozenset({CapTier.MID, CapTier.LARGE})
# the sections whose rows carry an approximate market cap: the Cash & burn tab's, and ``all`` (the whole queue); any
# other section's ``cap_usd`` / ``cap_tier`` are null and its caps are not computed
_CAPPED_SECTIONS: frozenset[str] = frozenset({"cash_burn", "all"})
_QUEUE_SORT_DEFAULT: dict[QueueSort, QueueOrder] = {
    "cards": "desc",
    "ticker": "asc",
    "name": "asc",
    "waiting": "desc",
    "size": "asc",
}
# the queue's pseudo-flag: a newer filing waits beside the value shown (not an extractor flag)
NEWER_FILING_FLAG = "newer-filing"
# a share count shown past the age limit (steward W3): listed for review, never dropped
PAST_AGE_LIMIT = "past-age-limit"
ATTEMPTS_SHOWN = 10  # the company read's recent extraction attempts
# Fact Coverage: the state filter (a ``ValueState``, or ``pending`` = a newer candidate waits beside the value
# shown), which value the filter reads, and the sorts
CoverageState = Literal["no_value", "from_filing", "awaiting_steward", "verified", "pending"]
CoverageValue = Literal["any", "shares_outstanding", "cash_burn"]
CoverageSort = Literal["cards", "ticker", "name", "shares_age", "cash_burn_age", "open_flags"]
_COVERAGE_SORT_DEFAULT: dict[CoverageSort, QueueOrder] = {
    "cards": "desc",
    "ticker": "asc",
    "name": "asc",
    "shares_age": "desc",
    "cash_burn_age": "desc",
    "open_flags": "desc",
}
# the company read's page of CLOSED user flags (newest closed first); every open one is always listed
FLAGS_CLOSED_LIMIT_DEFAULT = flags.CLOSED_SHOWN
FLAGS_CLOSED_LIMIT_MAX = 100
FLAGS_CLOSED_OFFSET_MAX = 100_000


# --- response models (no limits: built from stored rows) ---------------------------------------------------------


class PlatformDecisionOut(BaseModel):
    """One steward decision: ``action`` ``approve`` / ``correct`` / ``dismiss`` / ``undo``; ``candidate_id`` the
    candidate it closes (approve, dismiss; a correct may name one); ``fact_id`` the fact version it wrote (approve,
    correct); ``revokes`` the decision an undo undoes; ``decided_by`` the steward's email; ``undone`` = a later undo
    names it."""

    id: UUID
    action: str
    candidate_id: UUID | None = None
    fact_id: UUID | None = None
    revokes: UUID | None = None
    reason: str | None = None
    decided_by: str
    recorded_at: datetime
    undone: bool = False


class PlatformPaceOut(BaseModel):
    """A cash-and-burn value's year-to-date pace (V2 extractor correctness PR 3, ``domain.burn_pace``), read from its
    pace columns (0209; else, before 0209, its note): the pace per quarter (burn sign: positive = burning), its span in days, the months of runway that pace
    implies (None when it generates cash or no cash is on file), and the caveat sentence when last quarter is far off
    that pace (None on a steady reading). Display only."""

    ytd_quarterly_burn_usd: float
    ytd_days: int
    ytd_runway_months: float | None = None
    caveat: str | None = None


class PlatformCandidateOut(BaseModel):
    """One extractor candidate (``extraction_candidate``): ``outcome`` ``flag`` (a value awaiting the steward,
    with its ``flags``) or ``nothing`` (no value found; ``reason`` says why). ``decision`` = the standing decision
    that closes it, or None (open). ``located_passages`` = the filing excerpts behind it; a stored passage that
    does not read as one is counted in ``passages_unreadable``, never dropped silently."""

    id: UUID
    security_id: UUID
    fact_type: str
    outcome: str
    reason: str | None = None
    flags: list[str] = Field(default_factory=list)
    source: str | None = None
    source_ref: HttpUrlOut = None
    event_date: date | None = None
    shares: float | None = None
    cash_usd: float | None = None
    quarterly_burn_usd: float | None = None
    statement_currency: str | None = None
    # the investment part inside ``cash_usd`` as the extractor read it (0208); None = no split recorded
    investments_usd: float | None = None
    # ordinary shares per ADS (a fraction allowed: 0.1, W4) and the date of a stated change after the count or of
    # the ADR termination (``domain.ads``)
    ads_ratio: float | None = None
    ads_ratio_status: str | None = None
    ads_ratio_changes_on: date | None = None
    # 0229 (``domain.ads``): the filing date of the filing that stated the ratio, and the day whose share basis the
    # count is stated on (the cap scales from it, not from the count's date)
    ads_ratio_read_on: date | None = None
    count_basis_date: date | None = None
    filing_accession: str | None = None
    filing_accepted: datetime | None = None
    note: str | None = None
    pace: PlatformPaceOut | None = (
        None  # the burn's year-to-date pace (0209 columns, else the note)
    )
    located_passages: list[LocatedPassage] = Field(default_factory=list)
    passages_unreadable: int = 0
    recorded_at: datetime
    decision: PlatformDecisionOut | None = None


class PlatformAppliedValueOut(BaseModel):
    """One stored fact version: ``valid_from`` the filing's date, ``ratified_by`` who set it (``auto``, an email,
    or ``operator`` for a carried V1 row), ``vouched`` confirm/override provenance. ``source_ref`` is ``None`` on
    the wire unless it is a plain http(s) URL (``domain.links``). A cash/burn version's ``currency`` is its
    statement's ISO code (the ``*_usd`` figures are in it) and ``investments_usd`` the investment part inside
    ``cash_usd`` (0208); None = not recorded, never "USD" or 0 (a V1 row carries neither)."""

    id: UUID
    source: str | None = None
    source_ref: HttpUrlOut = None
    valid_from: date
    recorded_at: datetime
    ratified_by: str | None = None
    vouched: str | None = None
    note: str | None = None
    pace: PlatformPaceOut | None = (
        None  # the burn's year-to-date pace (0209 columns, else the note)
    )
    shares: float | None = None
    # ordinary shares per ADS (a fraction allowed: 0.1, W4) and the date of a stated change after the count or of
    # the ADR termination (``domain.ads``)
    ads_ratio: float | None = None
    ads_ratio_status: str | None = None
    ads_ratio_changes_on: date | None = None
    # 0229 (``domain.ads``): the filing date of the filing that stated the ratio, and the day whose share basis the
    # count is stated on (the cap scales from it, not from the count's date)
    ads_ratio_read_on: date | None = None
    count_basis_date: date | None = None
    filing_accession: str | None = None
    filing_accepted: datetime | None = None
    cash_usd: float | None = None
    quarterly_burn_usd: float | None = None
    currency: str | None = None
    investments_usd: float | None = None


class PlatformVersionOut(PlatformAppliedValueOut):
    """Every stored version, oldest first; ``set_aside`` = an undone approve or correct wrote it, so every read
    skips it."""

    set_aside: bool = False


class PlatformPinEventOut(BaseModel):
    """The newest pin event of a value: ``action`` ``pin`` or ``unpin``, ``decided_by`` the steward's email,
    ``note`` why (optional), ``recorded_at`` when."""

    action: str
    decided_by: str
    note: str | None = None
    recorded_at: datetime


class VendorComparisonOut(BaseModel):
    """One comparison of a share count with the vendor's count. ``outcome``: ``agrees`` (the gap is at or under the
    threshold), ``differs`` (over it), ``not_comparable`` (no count to compare, or the ADS ratio or the share basis
    is not settled: ``kind`` and ``reason`` say which) or ``no_reading`` (the vendor does not list the symbol or
    states no count). With ``agrees`` and ``differs``: ``stored_shares`` the platform's count as stored (the
    filing's own ordinary count, the number the page shows); ``shares_per_ads`` the ordinary shares per ADS it was
    divided by (None = not an ADS: the vendor's count is in shares); ``split_factor`` the factor of the listed
    splits since the count's share basis it was divided by (1 = none; under 1 = a forward split, so the count
    grew); ``stored_in_vendor_units`` the result, ``stored_shares`` / ``shares_per_ads`` / ``split_factor``: a
    CONVERTED count, equal to ``stored_shares`` only when neither factor applies; ``gap_pct`` that converted count
    minus the vendor's, in percent of the vendor's (positive = the platform's is higher). It never says which
    side is right."""

    outcome: Literal["agrees", "differs", "not_comparable", "no_reading"]
    stored_shares: float | None = None
    shares_per_ads: float | None = None
    split_factor: float | None = None
    stored_in_vendor_units: float | None = None
    gap_pct: float | None = None
    kind: str | None = None
    reason: str | None = None


class VendorFilingHitOut(BaseModel):
    """One SEC document the vendor's number appears in: the filing's ``form``, the day it was ``filed``, its
    ``accession`` and the ``url`` of the document. It says the digits appear there, not what they count.
    """

    form: str | None = None
    filed: date | None = None
    accession: str
    url: HttpUrlOut = None


class VendorFilingSearchOut(BaseModel):
    """The search of the company's own SEC filings (EDGAR full-text search) for the vendor's exact number.
    Steward evidence only: a hit says the number APPEARS in a filing, never that it is a share count, and nothing
    is saved, changed or approved by it. ``searched_text`` the phrase searched (the vendor's count with thousands
    commas); ``status``: ``found`` (it appears in at least one filing), ``not_found`` (the search answered with no
    hit) or ``not_searched`` (no search was made; ``reason`` says why, in one line); ``total_hits`` the search's
    own total (one hit is one document; None when not searched); ``searched_on`` the market day it was stored;
    ``hits`` the newest filings it appears in (at most 5, newest first)."""

    searched_text: str
    status: Literal["found", "not_found", "not_searched"]
    reason: str | None = None
    total_hits: int | None = None
    searched_on: date
    hits: list[VendorFilingHitOut] = Field(default_factory=list)


class VendorShareCheckOut(BaseModel):
    """A second source's latest stored reading of a company's share count, beside the platform's. Steward evidence
    only: it never saves, changes or approves a value. ``vendor`` the source's name; ``symbol`` the symbol read and
    ``read_on`` the market day of the read (the vendor states no date for its count, so it may be older or newer
    than the platform's); ``listed`` whether the vendor lists the symbol, with its ``type`` code and ``active``;
    ``weighted_shares`` its count (None = it states none, never zero); ``threshold_pct`` the gap at or under which
    two counts agree. ``shown`` compares the count shown; ``candidate`` the candidate awaiting the steward (None =
    none waits with a count). ``filing_search``: where the vendor's exact number appears in the company's own SEC
    filings (None = this count was never searched: it does not differ, or the search has not run yet).
    """

    vendor: str
    symbol: str
    read_on: date
    listed: bool
    type: str | None = None
    active: bool | None = None
    weighted_shares: float | None = None
    threshold_pct: float
    shown: VendorComparisonOut
    candidate: VendorComparisonOut | None = None
    filing_search: VendorFilingSearchOut | None = None


class PlatformValueOut(BaseModel):
    """One value of a company. ``state``: ``no_value`` (``reason`` says why) / ``from_filing`` / ``awaiting_steward``
    / ``verified``; ``ratifier`` ``machine`` / ``carried`` / ``steward``; ``value`` the value the meters show;
    ``awaiting`` the flag waiting when there is no value; ``pending`` a newer flag beside a shown value; ``pinned``
    the steward reviews every future filing value by hand; ``pin`` the newest pin event (who pinned or unpinned,
    when and why; None = never pinned). ``candidates`` (newest 20) and ``decisions`` (newest 50) are newest first.
    ``vendor_check`` (the share count only): a second source's latest stored reading and how it compares (None =
    no reading is stored). ``withheld`` (the share count only): the steward withheld this old count on the Stale
    companies tab; ``value`` is the count withheld: on a live view users see no count and no market cap from it (the
    values block, the Workbench, the dashboards, Build Studio), and the card's data flags raise no market-cap flag.
    """

    fact_type: str
    state: str
    reason: str | None = None
    ratifier: str | None = None
    pinned: bool = False
    withheld: bool = False
    value: PlatformAppliedValueOut | None = None
    awaiting: PlatformCandidateOut | None = None
    pending: PlatformCandidateOut | None = None
    versions: list[PlatformVersionOut] = Field(default_factory=list)
    candidates: list[PlatformCandidateOut] = Field(default_factory=list)
    decisions: list[PlatformDecisionOut] = Field(default_factory=list)
    pin: PlatformPinEventOut | None = None
    vendor_check: VendorShareCheckOut | None = None


class PlatformExtractionAttemptOut(BaseModel):
    """One background-extraction attempt of the company (``platform_extraction_attempt``): ``run_kind`` who ran it
    (``nightly``, ``onboarding``, ``backfill``, ``steward``, ``get_data``); ``status`` ``done`` (the machine writer
    ran: ``shares_reason`` / ``cash_reason`` its reason per value type), ``error`` (``error``: one line, why),
    ``busy`` (another writer held the company; nothing written) or ``skipped`` (``detail``, e.g. no CIK).
    """

    id: UUID
    recorded_at: datetime
    run_kind: str
    status: str
    shares_reason: str | None = None
    cash_reason: str | None = None
    error: str | None = None
    detail: str | None = None


class PlatformUserFlagOut(BaseModel):
    """One flag on a value of this company, as the steward reads it (W5c): a user's flag or an audit finding
    (``origin``, 0228). Steward routes only: it names the raiser (``user_email``, decision B4 (a); on an audit
    finding, the steward who ran the audit).

    - ``origin`` ``user`` (a plain user's flag) or ``audit`` (a finding of the share-count audit, which no user
      reads).
    - ``value_type`` ``shares_outstanding`` / ``cash_burn``; ``note`` the user's words, or the audit's findings,
      plain text as stored; ``opened_at`` when it was raised (for a reopen row: when the steward reopened it);
      ``first_opened_at`` when the ORIGINAL flag at the root of its reopen chain was raised (``opened_at`` on a
      flag that reopens nothing): a ``fixed`` close names a decision recorded at or after it.
    - ``current_when_flagged``: what the server recorded as current when it was raised: ``value`` (``seen_value``,
      the stored version, ``set_aside`` if an undo has since set it aside), ``withheld`` (a share count the steward
      had withheld from users on the Stale companies tab: ``seen_value`` is that count, which the user did not see),
      ``awaiting`` (``seen_candidate``, the candidate that was awaiting the steward) or ``none`` (no value yet). None
      of the two when the row is gone.
    - ``reopens`` the closed flag this row reopens and ``reopened_by`` the steward who reopened it (0211);
      ``reopened_as`` the row that later reopened THIS one.
    - Closed: ``closed_at``, ``closed_by`` (a steward's email, or ``user`` for the user's own withdrawal),
      ``outcome`` ``fixed`` / ``kept`` / ``withdrawn``, ``outcome_note`` (the steward's note, plain text: to the
      user on a user's flag, for the record on an audit finding). ``fixed_decision`` the approve or correct a ``fixed`` close names; ``fixed_decision_undone`` = that
      decision has since been undone (the closed row is never rewritten: reopen the flag if the fix no longer
      stands).
    - ``can_reopen``; ``reopen_refusal`` the fixed sentence the reopen route would answer (None when it can).
    - ``superseded``: an OPEN share-count audit finding on a value since replaced (another fact is shown now:
      ``platform_values.flags.is_replaced``). It stays open and listed; it is not owed.
    """

    id: UUID
    origin: Literal["user", "audit"] = "user"
    value_type: str
    user_email: str | None = None
    note: str | None = None
    opened_at: datetime
    first_opened_at: datetime
    current_when_flagged: Literal["value", "withheld", "awaiting", "none"]
    seen_value: PlatformVersionOut | None = None
    seen_candidate: PlatformCandidateOut | None = None
    reopens: UUID | None = None
    reopened_by: str | None = None
    reopened_as: UUID | None = None
    closed_at: datetime | None = None
    closed_by: str | None = None
    outcome: str | None = None
    outcome_note: str | None = None
    fixed_decision: PlatformDecisionOut | None = None
    fixed_decision_undone: bool = False
    can_reopen: bool = False
    reopen_refusal: str | None = None
    superseded: bool = False


class PlatformUserFlagsOut(BaseModel):
    """The company's flags of one origin (its users' flags, or its audit findings): every ``open`` one (oldest
    first) and one page of ``closed`` ones (newest closed first, ``closed_offset`` / ``closed_limit``);
    ``closed_total`` counts every closed one of that origin, so an old closed flag (and its Reopen) stays reachable
    by paging."""

    open: list[PlatformUserFlagOut] = Field(default_factory=list)
    closed: list[PlatformUserFlagOut] = Field(default_factory=list)
    closed_total: int = 0
    closed_offset: int = 0
    closed_limit: int = FLAGS_CLOSED_LIMIT_DEFAULT


class CompanySplitOut(BaseModel):
    """One split on the company's split list (the newest version of it, any status: ``confirmed``, ``announced``,
    ``needs_review``, or set aside as ``rejected`` / ``revoked``). ``effective_date`` its first session on the new
    basis; ``ratio_from`` old shares became ``ratio_to`` new ones, and ``label`` says it in words ("2-for-1 forward
    split", ``domain.splits.ratio_label``); ``sec_accession`` / ``sec_document`` the SEC filing that states it, when
    one was read. Steward evidence for a share count's basis: it decides nothing here."""

    key_date: date
    effective_date: date
    ratio_from: float
    ratio_to: float
    label: str
    status: str
    sec_accession: str | None = None
    sec_document: str | None = None


class CompanyValuesOut(BaseModel):
    """A company's two platform values (the steward's company page). ``attempts``: the company's newest
    background-extraction attempts (at most 10, newest first; W4d), whoever ran them. ``flags``: its users' flags
    (W5c). ``findings``: its share-count audit findings (0228), each paged on its own. ``splits``: every split on
    its split list, oldest first (evidence for a share count's basis). ``cap_usd`` / ``cap_tier`` its approximate
    market cap today and its band, as the queue computes them (``live_caps``); when unknown, ``cap_gap`` says why
    (the ``Gap`` key, or ``unreadable`` when the read failed) and ``cap_note`` the specific reason in words, when
    there is one. Steward evidence, display
    only."""

    security_id: UUID
    ticker: str | None = None
    name: str | None = None
    shares: PlatformValueOut
    cash_burn: PlatformValueOut
    attempts: list[PlatformExtractionAttemptOut] = Field(default_factory=list)
    flags: PlatformUserFlagsOut = Field(default_factory=PlatformUserFlagsOut)
    findings: PlatformUserFlagsOut = Field(default_factory=PlatformUserFlagsOut)
    splits: list[CompanySplitOut] = Field(default_factory=list)
    cap_usd: float | None = None
    cap_tier: Literal["nano", "micro", "small", "mid", "large"] | None = None
    cap_gap: str | None = None
    cap_note: str | None = None


class PlatformAwaitingItemOut(BaseModel):
    """One company-and-type with a flagged candidate waiting for the steward: no value shown (``state``
    ``awaiting_steward``), or the candidate is newer than the value shown (``value``)."""

    security_id: UUID
    ticker: str | None = None
    name: str | None = None
    fact_type: str
    state: str
    candidate: PlatformCandidateOut
    value: PlatformAppliedValueOut | None = None


class PlatformAwaitingOut(BaseModel):
    """The steward's queue, newest candidate first: ``items`` (at most ``limit``) and ``total`` (all waiting)."""

    items: list[PlatformAwaitingItemOut] = Field(default_factory=list)
    total: int = 0


class PlatformQueueValueOut(BaseModel):
    """One value of a queue row that waits for the steward: ``state`` (``awaiting_steward``, or the state of the
    value shown when a newer flag is pending beside it), the flagged ``candidate``, and ``value`` the value shown
    (set only when the candidate is pending beside it)."""

    state: str
    candidate: PlatformCandidateOut
    value: PlatformAppliedValueOut | None = None


class PlatformAgedValueOut(BaseModel):
    """A share count shown past the age limit (steward W3): the value (it stays shown), its age in days and the
    limit (``ExtractorConfig.shares_max_age_days``). It waits for review: a newer count (Fix, or a newer filing).
    ``stale_reason``: the reason the steward recorded for it on the Stale companies tab (``late_filer``,
    ``rare_reporter``, or a permanent one not yet decided), else None. A decided company is not listed.
    """

    value: PlatformAppliedValueOut
    age_days: int
    limit_days: int
    stale_reason: str | None = None


class PlatformSupersededFindingOut(BaseModel):
    """An open share-count audit finding on a value since replaced (``platform_values.flags``): ``opened_at`` when it
    was raised, ``seen_value`` the stored version it was about (``set_aside`` when an undo has since set it aside;
    None if it cannot be read) and ``shown_value`` the share count the as-of read shows today (None = no value
    shown). It stays open; it is not owed."""

    opened_at: datetime
    seen_value: PlatformVersionOut | None = None
    shown_value: PlatformAppliedValueOut | None = None


class PlatformQueueItemOut(BaseModel):
    """One company with anything waiting (one row per company): ``cards`` how many live cards hold it, across every
    workspace (a number only, never whose); ``pen_only`` every row it sits in is a Discovered pen; ``waiting_since``
    the oldest of its waiting candidates, its open flags from users, its open audit findings and its aged share
    count; ``shares`` / ``cash_burn`` the candidate that waits (None = none for that value); ``open_flags`` how many
    open flags from users it has (W5c; a number only, never whose or what note); ``open_findings`` how many open
    audit findings (0228; a number only) on the share count shown today (or another value): a finding on a share
    count since replaced is not counted there but listed in ``superseded_findings`` (the value it was about and the
    value shown now; never owed); ``aged_shares`` its share count shown past the age limit
    (steward W3, flag ``past-age-limit``), None otherwise. A company with only open flags or findings, or only an aged
    share count, has both values None. ``vendor_check``: a second source's latest stored reading of its share count
    and how it compares with the count shown and with the waiting candidate (None = no reading is stored).
    ``open_flags_cash_burn`` / ``open_findings_cash_burn``: how many of those open flags and findings are on its cash
    and burn (the rest are on its share count). ``cap_usd`` its APPROXIMATE market cap (the latest close times the
    share count shown, divided by the ADS ratio for an ADR, on the close's split basis: the dashboards' own rule,
    ``platform_values.market_cap.live_caps``) and ``cap_tier`` its band (``domain.market_cap``); both None = unknown (no
    count or no recent close, a count the steward withheld, an unread ADS ratio, an unsettled share basis, or a split
    awaiting review). ``cap_gap`` / ``cap_note``: why a cap that was computed is unknown (``platform_values.market_cap``'s
    ``Gap`` key and its reason in words, None when it gives none); both None when the cap is known or not computed.
    Display only: it orders and folds the queue, it decides nothing.
    """

    security_id: UUID
    ticker: str | None = None
    name: str | None = None
    cards: int = 0
    pen_only: bool = False
    waiting_since: datetime
    shares: PlatformQueueValueOut | None = None
    cash_burn: PlatformQueueValueOut | None = None
    open_flags: int = 0
    open_findings: int = 0
    open_flags_cash_burn: int = 0
    open_findings_cash_burn: int = 0
    superseded_findings: list[PlatformSupersededFindingOut] = Field(default_factory=list)
    aged_shares: PlatformAgedValueOut | None = None
    vendor_check: VendorShareCheckOut | None = None
    cap_usd: float | None = None
    cap_tier: Literal["nano", "micro", "small", "mid", "large"] | None = None
    cap_gap: str | None = None
    cap_note: str | None = None


class PlatformQueueFlagCountOut(BaseModel):
    """One flag slug and how many companies wait with it (``newer-filing`` = a newer filing waits beside the value
    shown)."""

    flag: str
    count: int


class PlatformQueueSectionCountsOut(BaseModel):
    """Companies waiting per section (a company waiting on two sections counts in both): ``user_flags`` with an
    open flag from a user on anything but cash and burn, ``audit_findings`` with an open audit finding on anything
    but cash and burn (on a share count, only one about the count shown today),
    ``cash_burn`` with a cash and burn waiting or an open flag or finding on it, ``shares_outstanding`` with a share
    count waiting; ``facts`` each company of the first two and the last ONCE (everything but cash and burn).
    ``superseded_findings``: companies with an open share-count audit finding on a value since replaced, companies
    only in a Discovered pen INCLUDED (the one count that keeps them: nothing in it is owed); never counted in
    ``facts``. ``audit_must_see``: companies the scheduled share-count audit's stored run says may show a wrong
    number and that are OWED there (``GET /admin/share-audit``, the Audit findings card's "May show a wrong number"
    list): no open audit finding on the value shown now, the value unchanged since the audit read it, not kept since,
    no user's flag open on it, and on a card outside a Discovered pen; ``facts`` counts each one not already in it
    ONCE. ``audit_must_see_listed``: every value that list shows, owed or not (never counted in ``facts``).
    """

    facts: int = 0
    user_flags: int = 0
    audit_findings: int = 0
    superseded_findings: int = 0
    audit_must_see: int = 0
    audit_must_see_listed: int = 0
    cash_burn: int = 0
    shares_outstanding: int = 0


class PlatformQueueSizeCountsOut(BaseModel):
    """Companies of the requested section and flag per size group, companies only in a Discovered pen left out:
    ``small_caps`` nano, micro and small caps and every unknown cap; ``rest`` mid and large caps."""

    small_caps: int = 0
    rest: int = 0


class PlatformQueueFlagCountsOut(BaseModel):
    """Per waiting value, each flag slug of its waiting candidates and how many companies carry it, most first, then
    by slug."""

    cash_burn: list[PlatformQueueFlagCountOut] = Field(default_factory=list)
    shares_outstanding: list[PlatformQueueFlagCountOut] = Field(default_factory=list)


class PlatformQueueOut(BaseModel):
    """The steward's queue page: ``items`` in queue order (pen-only last, then most cards, then the longest wait,
    then the id); ``total`` every company waiting and ``pen_only_total`` the pen-only ones, whatever the page and
    ``pen`` (both follow the requested ``section``, ``flag`` and ``size_group``, and each item's ``waiting_since``
    is that section's wait). ``section_counts`` and ``flag_counts`` always count the companies NOT only in a
    Discovered pen across the whole queue, whatever the section, flag, pen and page asked for, except that with a
    ``size_group`` ``flag_counts`` count only that group of the requested section. ``size_counts`` counts them per
    size group within the requested section and flag, on a request that sorts or groups by size (None otherwise).
    """

    items: list[PlatformQueueItemOut] = Field(default_factory=list)
    total: int = 0
    pen_only_total: int = 0
    section_counts: PlatformQueueSectionCountsOut = Field(
        default_factory=PlatformQueueSectionCountsOut
    )
    flag_counts: PlatformQueueFlagCountsOut = Field(default_factory=PlatformQueueFlagCountsOut)
    size_counts: PlatformQueueSizeCountsOut | None = None


class PlatformCoverageValueOut(BaseModel):
    """One value of a Fact Coverage row. ``state`` is the ``ValueState`` (``no_value`` with its ``reason``,
    ``from_filing``, ``awaiting_steward``, ``verified``); ``pending`` a newer candidate waits beside the value
    shown; ``pinned`` the steward reviews every future filing value by hand. With a value shown: ``ratifier``
    (``machine`` / ``carried`` / ``steward``), ``ratified_by`` who set it (``auto``, ``operator`` or the steward's
    email), ``valid_from`` its date and ``age_days`` its age on the read's market date. ``open_flags`` counts the
    open flags from users on this value and ``open_findings`` its open audit findings, none on a value since replaced
    (numbers only, never whose or what note)."""

    state: str
    reason: str | None = None
    pending: bool = False
    pinned: bool = False
    ratifier: str | None = None
    ratified_by: str | None = None
    valid_from: date | None = None
    age_days: int | None = None
    open_flags: int = 0
    open_findings: int = 0


class PlatformCoverageItemOut(BaseModel):
    """One company on at least one live card: ``cards`` how many live cards hold it across every workspace (a
    number only, never whose) and ``pen_only`` whether every row it sits in is a Discovered pen, then the state of
    its share count and of its cash and burn."""

    security_id: UUID
    ticker: str | None = None
    name: str | None = None
    cards: int
    pen_only: bool = False
    shares: PlatformCoverageValueOut
    cash_burn: PlatformCoverageValueOut


class PlatformCoverageStateCountsOut(BaseModel):
    """Companies per state for one value type. The four states add up to the companies counted; ``pending`` (a
    newer candidate beside the value shown), ``open_flags`` (at least one open flag from a user on the value) and
    ``open_findings`` (at least one open audit finding on it) each count companies already counted in a state.
    """

    no_value: int = 0
    from_filing: int = 0
    awaiting_steward: int = 0
    verified: int = 0
    pending: int = 0
    open_flags: int = 0
    open_findings: int = 0


class PlatformCoverageTotalsOut(BaseModel):
    """What the page rests on: ``companies`` on at least one live card (``pen_only`` of them only in a Discovered
    pen), and the state counts of each value type over ALL of them, whatever the filter and the page.
    """

    companies: int = 0
    pen_only: int = 0
    shares_outstanding: PlatformCoverageStateCountsOut = Field(
        default_factory=PlatformCoverageStateCountsOut
    )
    cash_burn: PlatformCoverageStateCountsOut = Field(
        default_factory=PlatformCoverageStateCountsOut
    )


class PlatformCoverageOut(BaseModel):
    """A Fact Coverage page: ``items`` in the requested order, ``total`` the companies the filter keeps (whatever
    the page), ``totals`` the header over every company on a live card, and ``market_day`` the day ages count to.
    """

    items: list[PlatformCoverageItemOut] = Field(default_factory=list)
    total: int = 0
    totals: PlatformCoverageTotalsOut = Field(default_factory=PlatformCoverageTotalsOut)
    market_day: date


class VendorDisagreeItemOut(BaseModel):
    """One company whose share count shown differs from the vendor's latest stored reading."""

    security_id: UUID
    ticker: str | None = None
    name: str | None = None
    vendor_check: VendorShareCheckOut


class VendorDisagreesOut(BaseModel):
    """The companies whose share count shown differs from the vendor's latest stored reading: ``items`` (one page,
    largest absolute gap first) and ``total`` (all that differ). The header counts every company with a share count
    shown (``shown``), and adds up to it: ``agrees``, ``differs``, ``not_comparable`` (the ADS ratio or the share
    basis is not settled), ``no_vendor_count`` (the vendor does not list the symbol or states no count) and
    ``never_read`` (no reading is stored). ``oldest_read_on`` / ``newest_read_on`` span those companies' latest
    readings (None = none was ever read); ``threshold_pct`` the gap at or under which two counts agree;
    ``market_day`` the day the counts are scaled to."""

    items: list[VendorDisagreeItemOut] = Field(default_factory=list)
    total: int = 0
    shown: int = 0
    agrees: int = 0
    differs: int = 0
    not_comparable: int = 0
    no_vendor_count: int = 0
    never_read: int = 0
    oldest_read_on: date | None = None
    newest_read_on: date | None = None
    threshold_pct: float
    market_day: date


ExtractValueOutcome = Literal[
    "applied",  # a newer clean filing value was written (``fact_id``)
    "flagged",  # a flagged value awaits the steward (``candidate_id``; ``written`` False = the same one already did)
    "pinned",  # the company is pinned: a clean value awaits the steward instead of being applied
    "nothing_found",  # the filings gave no value of this type (``reason`` the extractor's)
    "already_on_file",  # this filing's value is already stored: nothing written
    "older_than_on_file",  # dated on or before the value shown: nothing written
    "after_today",  # dated after today, so never shown: nothing written
    "failed",  # the fetch or the write failed (``reason`` the attempt's one line): nothing written
    "skipped",  # nothing could be read (``reason``, e.g. no CIK): nothing fetched
]


class PlatformExtractValueOut(BaseModel):
    """What one "Extract now" did for ONE value type. ``outcome`` (above); ``reason`` the extractor's reason for a
    ``nothing_found``, the attempt's one-line error for ``failed``, the detail for ``skipped``; ``written`` = a row
    was appended for this type now; ``fact_id`` / ``candidate_id`` the fact or candidate that stands for it;
    ``decided_action`` = nothing was written because the same flagged reading was already decided (``approve`` /
    ``correct`` / ``dismiss``, the standing decision on ``candidate_id``): this reading is not queued again (another
    flag may still wait), and undoing that decision lets it queue again. None when the reading was written or still awaits.
    """

    outcome: ExtractValueOutcome
    reason: str | None = None
    written: bool = False
    fact_id: UUID | None = None
    candidate_id: UUID | None = None
    decided_action: Literal["approve", "correct", "dismiss"] | None = None


class PlatformExtractAttemptOut(BaseModel):
    """The attempt one "Extract now" recorded (one ``platform_extraction_attempt`` row, ``run_kind`` ``steward``):
    ``status`` ``done`` / ``error`` / ``skipped`` (a busy company answers 409 instead), ``error`` its one line,
    ``live_fetches`` the SEC requests it made, and the outcome per value type."""

    attempt_id: UUID | None = None
    status: Literal["done", "error", "skipped"]
    error: str | None = None
    detail: str | None = None
    live_fetches: int | None = None
    shares: PlatformExtractValueOut
    cash_burn: PlatformExtractValueOut


class PlatformExtractOut(BaseModel):
    """The answer of "Extract now": what the attempt did (``attempt``) and the company's values after it
    (``company``, the same shape every steward write answers)."""

    attempt: PlatformExtractAttemptOut
    company: CompanyValuesOut


# --- request models (bounded: domain/text_types.py) --------------------------------------------------------------


class PlatformApproveIn(BaseModel):
    """``note`` (required, at least 20 characters after trimming): why the value is right, stored on the decision
    (the filing, the sentence that decides it, the second source). The fact keeps the candidate's own note.
    """

    note: Prose


class _CorrectBase(BaseModel):
    """The filing the value comes from (``source_ref``, required) and the value's as-of date, the date the filing
    states it as of, never its filing date (``event_date``: on or after the value shown and not after today), the
    ``note`` (required, at least 20 characters after trimming: the filing, the sentence that decides it, the second
    source; stored only on the decision, never on the fact, whose note users' meters show), and an optional ``candidate_id`` the fix closes (this company's and
    type's, still open).
    """

    source_ref: UrlText
    event_date: RequestDate
    note: Prose
    candidate_id: UUID | None = None


class PlatformCorrectSharesIn(_CorrectBase):
    """A share count: the ordinary count from the cover, and for an ADS name the ratio (``known``: ordinary shares
    per ADS, a fraction allowed — 0.1 for an ADS of one-tenth of a share), ``unread``, or ``terminated`` (the ADR
    program ended on ``ads_ratio_changes_on``). ``ads_ratio_changes_on`` with ``known``: a ratio change effective
    after the count's date (the ratio given is the one in force on the count's date). ``ads_ratio_read_on`` with
    ``known``: the filing date of the filing that stated the ratio. ``count_basis_date``: the day whose share basis
    the count is stated on (a filing made after a split often states a count dated before it on the post-split
    basis); the count's own date says it is on the pre-split basis. Never before ``event_date``."""

    fact_type: Literal["shares_outstanding"]
    shares: Shares
    ads_ratio: AdsRatio | None = None
    ads_ratio_status: Literal["known", "unread", "terminated"] | None = None
    ads_ratio_changes_on: RequestDate | None = None
    ads_ratio_read_on: RequestDate | None = None
    count_basis_date: RequestDate | None = None


class PlatformCorrectCashBurnIn(_CorrectBase):
    """Cash on hand and the quarterly burn (positive = cash used; zero or negative = cash-generative), in the
    statement's ``currency`` (an ISO code; omitted = not recorded), and the ``investments_usd`` part of the cash
    (short-term investments; never negative, never above the cash; omitted = no split recorded)."""

    fact_type: Literal["cash_burn"]
    cash_usd: Money
    quarterly_burn_usd: Money
    currency: CurrencyCode | None = None
    investments_usd: MoneyPart | None = None
    # the year-to-date pace (scaled to a quarter, burn sign) and its span, both or neither (0209); omitted = the
    # correction states no pace, and none is stored (an old pace in the note is dropped too)
    ytd_quarterly_burn_usd: Money | None = None
    ytd_burn_days: BurnDays | None = None


PlatformCorrectIn = Annotated[
    PlatformCorrectSharesIn | PlatformCorrectCashBurnIn, Field(discriminator="fact_type")
]


class PlatformDismissIn(BaseModel):
    """Why the candidate is dismissed (required, not blank)."""

    reason: Prose


class PlatformUndoIn(BaseModel):
    """Why (optional)."""

    reason: Prose | None = None


class PlatformPinIn(BaseModel):
    """Which value (``fact_type``) and why (optional)."""

    fact_type: FactTypeIn
    note: Prose | None = None


class PlatformFlagCloseIn(BaseModel):
    """Close a user's flag (W5c) or an audit finding. ``outcome`` ``fixed``: ``decision_id`` names the steward's
    approve or correct of the SAME company and value type that fixed it, still standing; ``note`` optional on a
    user's flag. ``kept``: the value stands; ``note`` (required, not blank) tells the user why; no ``decision_id``.
    An audit finding needs a ``note`` of at least 20 characters either way."""

    outcome: Literal["fixed", "kept"]
    note: Prose | None = None
    decision_id: UUID | None = None


# --- row -> response ---------------------------------------------------------------------------------------------


def _f(v: Any) -> float | None:
    return float(v) if v is not None else None


def _vendor_comparison(c: vendor_evidence.Comparison) -> VendorComparisonOut:
    k = c.check
    return VendorComparisonOut(
        outcome=k.outcome,
        stored_shares=_f(k.count),
        shares_per_ads=_f(c.shares_per_ads),
        split_factor=_f(k.split_factor),
        stored_in_vendor_units=_f(k.stored),
        gap_pct=k.gap_pct,
        kind=k.kind,
        reason=k.reason,
    )


def _filed(v: Any) -> date | None:
    """A stored filing day (``YYYY-MM-DD`` text) as a date; anything else is no date."""
    try:
        return date.fromisoformat(v) if isinstance(v, str) else None
    except ValueError:
        return None


def _filing_search(row: Mapping[str, Any] | None) -> VendorFilingSearchOut | None:
    """A stored filing search on the wire; no stored search of the reading's count = None."""
    if row is None:
        return None
    return VendorFilingSearchOut(
        searched_text=row["searched_text"],
        status=row["status"],
        reason=row.get("reason"),
        total_hits=row.get("total_hits"),
        searched_on=row["recorded_at"].astimezone(market_tz()).date(),
        hits=[
            VendorFilingHitOut(form=h.form, filed=_filed(h.filed), accession=h.accession, url=h.url)
            for h in vendor_evidence.filing_hits(row)
        ],
    )


def _vendor_check(
    ev: vendor_evidence.Evidence | None, threshold_pct: float
) -> VendorShareCheckOut | None:
    """A company's vendor evidence on the wire; no stored reading = None (never an object made up)."""
    if ev is None:
        return None
    r = ev.reading
    return VendorShareCheckOut(
        vendor=ev.vendor_name,
        symbol=r["symbol"],
        read_on=r["read_on"],
        listed=bool(r["listed"]),
        type=r.get("type"),
        active=r.get("active"),
        weighted_shares=_f(r.get("weighted_shares")),
        threshold_pct=threshold_pct,
        shown=_vendor_comparison(ev.shown),
        candidate=_vendor_comparison(ev.candidate) if ev.candidate is not None else None,
        filing_search=_filing_search(ev.filing_search),
    )


def _threshold() -> float:
    return float(get_settings().vendor_share_check_threshold_pct)


def _decision(d: Mapping[str, Any]) -> PlatformDecisionOut:
    return PlatformDecisionOut(
        id=d["id"],
        action=d["action"],
        candidate_id=d.get("candidate_id"),
        fact_id=d.get("fact_id"),
        revokes=d.get("revokes"),
        reason=d.get("reason"),
        decided_by=d["decided_by"],
        recorded_at=d["recorded_at"],
        undone=bool(d.get("undone")),
    )


def _passages(raw: Any) -> tuple[list[LocatedPassage], int]:
    out: list[LocatedPassage] = []
    unreadable = 0
    for p in raw or []:
        try:
            out.append(LocatedPassage.model_validate(p))
        except ValidationError:
            unreadable += 1
    return out, unreadable


def _candidate(
    c: Mapping[str, Any], decisions: Mapping[UUID, Mapping[str, Any]] | None = None
) -> PlatformCandidateOut:
    passages, unreadable = _passages(c.get("located_passages"))
    standing = (decisions or {}).get(c["id"])
    return PlatformCandidateOut(
        id=c["id"],
        security_id=c["security_id"],
        fact_type=c["fact_type"],
        outcome=c["outcome"],
        reason=c.get("reason"),
        flags=list(c.get("flags") or []),
        source=c.get("source"),
        source_ref=c.get("source_ref"),
        event_date=c.get("event_date"),
        shares=_f(c.get("shares")),
        cash_usd=_f(c.get("cash_usd")),
        quarterly_burn_usd=_f(c.get("quarterly_burn_usd")),
        statement_currency=c.get("statement_currency"),
        investments_usd=_f(c.get("investments_usd")),
        ads_ratio=ads.ratio_float(c),
        ads_ratio_status=c.get("ads_ratio_status"),
        ads_ratio_changes_on=c.get("ads_ratio_changes_on"),
        ads_ratio_read_on=c.get("ads_ratio_read_on"),
        count_basis_date=c.get("count_basis_date"),
        filing_accession=c.get("filing_accession"),
        filing_accepted=c.get("filing_accepted"),
        note=c.get("note"),
        pace=_pace(c),
        located_passages=passages,
        passages_unreadable=unreadable,
        recorded_at=c["recorded_at"],
        decision=_decision(standing) if standing is not None else None,
    )


def _pace(row: Mapping[str, Any]) -> PlatformPaceOut | None:
    """The year-to-date pace of a cash-and-burn row (a candidate or a stored version), or None."""
    # the caveat in the value's own currency: a version's stored ``currency``, a candidate's ``statement_currency``
    # and flags (``domain.cash_currency``)
    symbol = currency_symbol(
        row.get("currency") or row.get("statement_currency"),
        source=row.get("source"),
        flags=row.get("flags"),
    )
    pace = stored_pace(row, symbol=symbol)
    if pace is None:
        return None
    return PlatformPaceOut(
        ytd_quarterly_burn_usd=pace.ytd_quarterly_burn_usd,
        ytd_days=pace.ytd_days,
        ytd_runway_months=pace.ytd_runway_months,
        caveat=pace.caveat,
    )


def _value_fields(v: Mapping[str, Any]) -> dict[str, Any]:
    return dict(
        id=v["id"],
        source=v.get("source"),
        source_ref=v.get("source_ref"),
        valid_from=v["valid_from"],
        recorded_at=v["recorded_at"],
        ratified_by=v.get("ratified_by"),
        vouched=v.get("vouched"),
        note=v.get("note"),
        pace=_pace(v),
        shares=_f(v.get("shares")),
        ads_ratio=ads.ratio_float(v),
        ads_ratio_status=v.get("ads_ratio_status"),
        ads_ratio_changes_on=v.get("ads_ratio_changes_on"),
        ads_ratio_read_on=v.get("ads_ratio_read_on"),
        count_basis_date=v.get("count_basis_date"),
        filing_accession=v.get("filing_accession"),
        filing_accepted=v.get("filing_accepted"),
        cash_usd=_f(v.get("cash_usd")),
        quarterly_burn_usd=_f(v.get("quarterly_burn_usd")),
        currency=v.get("currency"),
        investments_usd=_f(v.get("investments_usd")),
    )


def _standing(decisions: list[Mapping[str, Any]]) -> dict[UUID, Mapping[str, Any]]:
    """Candidate id -> its standing decision (the newest closing decision no undo names), from the newest-first
    list the company read carries."""
    out: dict[UUID, Mapping[str, Any]] = {}
    for d in decisions:
        if d["action"] != "undo" and not d.get("undone") and d.get("candidate_id") is not None:
            out.setdefault(d["candidate_id"], d)
    return out


def _type_out(tv: state.TypeValues, conn: psycopg.Connection) -> PlatformValueOut:
    st: DerivedState = tv.state
    standing = _standing(tv.decisions)
    # a candidate decided by a decision older than the newest 50 still shows its decision: ONE batch read for every
    # candidate the list did not settle (the same rule, order and row shape as the per-candidate read)
    missing = [
        c["id"]
        for c in (st.awaiting, st.pending, *tv.candidates)
        if c is not None and c["id"] not in standing
    ]
    if missing:
        standing.update(repo.standing_decisions_for_candidates(conn, missing))
    return PlatformValueOut(
        fact_type=tv.fact_type,
        state=st.state.value,
        reason=st.reason,
        ratifier=st.ratifier,
        pinned=st.pinned,
        withheld=st.withheld,
        value=PlatformAppliedValueOut(**_value_fields(st.value)) if st.value is not None else None,
        awaiting=_candidate(st.awaiting, standing) if st.awaiting is not None else None,
        pending=_candidate(st.pending, standing) if st.pending is not None else None,
        versions=[
            PlatformVersionOut(**_value_fields(v), set_aside=bool(v.get("set_aside")))
            for v in tv.versions
        ],
        candidates=[_candidate(c, standing) for c in tv.candidates],
        decisions=[_decision(d) for d in tv.decisions],
        pin=(
            PlatformPinEventOut(
                action=tv.pin["action"],
                decided_by=tv.pin["decided_by"],
                note=tv.pin.get("note"),
                recorded_at=tv.pin["recorded_at"],
            )
            if tv.pin is not None
            else None
        ),
    )


def _attempt(a: Mapping[str, Any]) -> PlatformExtractionAttemptOut:
    return PlatformExtractionAttemptOut(
        id=a["id"],
        recorded_at=a["recorded_at"],
        run_kind=a["run_kind"],
        status=a["status"],
        shares_reason=a.get("shares_reason"),
        cash_reason=a.get("cash_reason"),
        error=a.get("error"),
        detail=a.get("detail"),
    )


def _flags_out(
    conn: psycopg.Connection,
    cv: state.CompanyValues,
    *,
    origin: flags.Origin,
    closed_offset: int,
    closed_limit: int,
) -> PlatformUserFlagsOut:
    """The company's flags of ``origin`` (its users' flags, or its audit findings), each resolved to readable fields
    from the company read already made (its versions, candidates and decisions); a seen candidate or a linked
    decision older than that read's window is fetched by id, one batch read per kind whatever the number of flags
    (the company page only, never the queue).
    """
    cf = flags.for_company(
        conn,
        cv.security_id,
        origin=origin,
        closed_limit=closed_limit,
        closed_offset=closed_offset,
    )
    roots = value_flag_repo.first_opened_at(conn, [r["id"] for r in (*cf.open, *cf.closed)])
    # the share-count fact shown now (``seen_of``'s pick): an open finding on another fact is superseded
    shown_fact_id = flags.seen_of(cv.shares.state)[0]
    versions: dict[UUID, Mapping[str, Any]] = {}
    candidates: dict[UUID, Mapping[str, Any]] = {}
    decisions: dict[UUID, Mapping[str, Any]] = {}
    standing: dict[UUID, Mapping[str, Any]] = {}
    for tv in (cv.shares, cv.cash_burn):
        versions.update({v["id"]: v for v in tv.versions})
        for c in (tv.state.awaiting, tv.state.pending, *tv.candidates):
            if c is not None:
                candidates[c["id"]] = c
        decisions.update({d["id"]: d for d in tv.decisions})
        standing.update(_standing(tv.decisions))
    # the seen candidates, their standing decisions and the linked decisions older than that window: ONE batch read
    # each, whatever the number of flags (the same rows the per-flag reads returned)
    rows = (*cf.open, *cf.closed)
    seen_ids = list(
        dict.fromkeys(
            r["seen_candidate_id"] for r in rows if r.get("seen_candidate_id") is not None
        )
    )
    if missing := [c for c in seen_ids if c not in candidates]:
        candidates.update(repo.candidates_by_id(conn, missing))
    if missing := [c for c in seen_ids if c not in standing]:
        standing.update(repo.standing_decisions_for_candidates(conn, missing))
    linked = [r["fixed_decision_id"] for r in rows if r.get("fixed_decision_id") is not None]
    if missing := [d for d in dict.fromkeys(linked) if d not in decisions]:
        decisions.update(repo.decisions_by_id(conn, missing))

    def seen_candidate(cid: UUID) -> PlatformCandidateOut | None:
        c = candidates.get(cid)
        if c is None:  # pragma: no cover - a foreign key holds it
            return None
        d = standing.get(cid)
        return _candidate(c, {cid: d} if d is not None else None)

    def one(row: Mapping[str, Any]) -> PlatformUserFlagOut:
        seen_fact, seen_cand = row.get("seen_fact_id"), row.get("seen_candidate_id")
        version = versions.get(seen_fact) if seen_fact is not None else None
        did = row.get("fixed_decision_id")
        decision = decisions.get(did) if did is not None else None
        refusal = flags.reopen_refusal(dict(row), cf)
        return PlatformUserFlagOut(
            id=row["id"],
            origin=row["origin"],
            value_type=row["value_type"],
            user_email=row.get("user_email"),
            note=row.get("note"),
            opened_at=row["opened_at"],
            first_opened_at=roots.get(row["id"], row["opened_at"]),
            current_when_flagged=flags.seen_word(dict(row)),
            seen_value=(
                PlatformVersionOut(
                    **_value_fields(version), set_aside=bool(version.get("set_aside"))
                )
                if version is not None
                else None
            ),
            seen_candidate=seen_candidate(seen_cand) if seen_cand is not None else None,
            reopens=row.get("reopens"),
            reopened_by=row.get("reopened_by"),
            reopened_as=cf.reopened_as.get(row["id"]),
            closed_at=row.get("closed_at"),
            closed_by=row.get("closed_by"),
            outcome=row.get("outcome"),
            outcome_note=row.get("outcome_note"),
            fixed_decision=_decision(decision) if decision is not None else None,
            fixed_decision_undone=bool(decision is not None and decision.get("undone")),
            can_reopen=refusal is None,
            reopen_refusal=VALUE_FLAG_SENTENCES[refusal] if refusal is not None else None,
            superseded=(
                row["origin"] == "audit"
                and row["value_type"] == "shares_outstanding"
                and row.get("closed_at") is None
                and flags.is_replaced(row.get("seen_fact_id"), shown_fact_id)
            ),
        )

    return PlatformUserFlagsOut(
        open=[one(r) for r in cf.open],
        closed=[one(r) for r in cf.closed],
        closed_total=cf.closed_total,
        closed_offset=closed_offset,
        closed_limit=closed_limit,
    )


def _company_out(
    conn: psycopg.Connection,
    security_id: UUID,
    *,
    flags_offset: int = 0,
    flags_limit: int = FLAGS_CLOSED_LIMIT_DEFAULT,
    findings_offset: int = 0,
    findings_limit: int = FLAGS_CLOSED_LIMIT_DEFAULT,
) -> CompanyValuesOut:
    day = market_today()
    cv = state.read_company(conn, security_id, asof=day)
    attempts = extraction_repo.latest_attempts(conn, [security_id], per_company=ATTEMPTS_SHOWN)
    threshold = _threshold()
    vendor = vendor_evidence.for_companies(
        conn, {security_id: cv.shares.state}, today=day, threshold_pct=threshold
    )
    shares = _type_out(cv.shares, conn)
    shares.vendor_check = _vendor_check(vendor.get(security_id), threshold)
    return CompanyValuesOut(
        security_id=cv.security_id,
        ticker=cv.ticker,
        name=cv.name,
        shares=shares,
        cash_burn=_type_out(cv.cash_burn, conn),
        attempts=[_attempt(a) for a in attempts.get(security_id, [])],
        flags=_flags_out(
            conn, cv, origin="user", closed_offset=flags_offset, closed_limit=flags_limit
        ),
        findings=_flags_out(
            conn, cv, origin="audit", closed_offset=findings_offset, closed_limit=findings_limit
        ),
        splits=[
            CompanySplitOut(
                key_date=v.key_date,
                effective_date=v.effective_date,
                ratio_from=float(v.ratio_from),
                ratio_to=float(v.ratio_to),
                label=ratio_label(v.ratio_from, v.ratio_to),
                status=v.status,
                sec_accession=v.sec_accession,
                sec_document=v.sec_document,
            )
            for v in split_repo.latest_versions(
                conn, tenant_id=DATA_TENANT_ID, security_ids=[security_id]
            )
        ],
        **_company_cap(conn, security_id, day),
    )


# the company page's ``cap_gap`` when its cap could not be computed (a fault in the read): never a blank that looks
# like a real absence
CAP_UNREADABLE = "unreadable"


def _company_cap(conn: psycopg.Connection, security_id: UUID, day: date) -> dict[str, Any]:
    """The company page's cap fields (``live_caps``), read inside a savepoint: a fault leaves the page working, the
    cap unknown with ``cap_gap`` ``unreadable`` ("could not be read" on the page)."""
    try:
        with conn.transaction():
            cell = live_caps(conn, [security_id], asof=day).get(security_id)
    except Exception:  # noqa: BLE001 — evidence on the page, never the page's failure
        _log.exception("company page: the market cap could not be read (%s)", security_id)
        return {
            "cap_usd": None,
            "cap_tier": None,
            "cap_gap": CAP_UNREADABLE,
            "cap_note": None,
        }
    return _cap_fields(cell)


def _read(
    conn: psycopg.Connection,
    security_id: UUID,
    user: CurrentUser,
    *,
    flags_offset: int = 0,
    flags_limit: int = FLAGS_CLOSED_LIMIT_DEFAULT,
    findings_offset: int = 0,
    findings_limit: int = FLAGS_CLOSED_LIMIT_DEFAULT,
) -> CompanyValuesOut:
    try:
        return _company_out(
            conn,
            security_id,
            flags_offset=flags_offset,
            flags_limit=flags_limit,
            findings_offset=findings_offset,
            findings_limit=findings_limit,
        )
    except LookupError as e:
        raise fail(404, PLATFORM_VALUE_NOT_FOUND, e, user=user) from e
    finally:
        conn.rollback()  # a read: end the transaction, hold no snapshot


def _act(
    conn: psycopg.Connection, user: CurrentUser, fn: Callable[[], StewardOutcome]
) -> CompanyValuesOut:
    """Run one steward action (it owns its transaction and the company lock), map its errors to the error
    contract, then answer the company's new state."""
    conn.rollback()  # end the request's read transaction: the action starts its own after the lock
    try:
        out = fn()
    except LookupError as e:
        raise fail(404, PLATFORM_VALUE_NOT_FOUND, e, user=user) from e
    except PlatformValueConflict as e:
        raise fail(409, PLATFORM_VALUE_SENTENCES[e.kind], e, user=user) from e
    except PlatformValueInvalid as e:
        raise fail(422, PLATFORM_VALUE_SENTENCES[e.kind], e, user=user) from e
    except CompanyLockBusy as e:
        raise fail(409, COMPANY_BUSY, e, user=user) from e
    return _read(conn, out.security_id, user)


def _flag_act(
    conn: psycopg.Connection, user: CurrentUser, fn: Callable[[], Mapping[str, Any]]
) -> CompanyValuesOut:
    """Run one steward action on a flag or an audit finding (it owns its transaction), map its refusals to the error contract
    (``VALUE_FLAG_SENTENCES``: a fixed sentence and a reference; the steward also sees the detail), then answer the
    flag's company's new state."""
    conn.rollback()  # end the request's read transaction: the action starts its own
    try:
        row = fn()
    except flags.FlagNotFound as e:
        raise fail(404, VALUE_FLAG_NOT_FOUND, e, user=user) from e
    except flags.FlagInvalid as e:
        raise fail(422, VALUE_FLAG_SENTENCES[e.kind], e, user=user) from e
    except flags.FlagConflict as e:
        raise fail(409, VALUE_FLAG_SENTENCES[e.kind], e, user=user) from e
    except CompanyLockBusy as e:
        raise fail(409, COMPANY_BUSY, e, user=user) from e
    return _read(conn, row["security_id"], user)


# --- the routes --------------------------------------------------------------------------------------------------


@router.get("/awaiting", response_model=PlatformAwaitingOut)
def list_awaiting(
    limit: int = Query(200, ge=1, le=AWAITING_LIMIT_MAX),
    conn: psycopg.Connection = Depends(get_conn),
) -> PlatformAwaitingOut:
    """The flagged candidates waiting for the steward, newest first: a company-and-type whose newest FLAG candidate
    is undecided (a newer "nothing" from a failed read does not hide it; a settled one for a period at least as new
    does), with no value shown (``awaiting_steward``) or dated after the value shown (``value``).
    Decided candidates and flags older than the value shown are not listed, nor a value-less ``no-current-sec-count``
    share-count candidate of a company decided on the Stale companies tab (while that decision applies). ``total``
    counts all. Read-only.
    """
    try:
        items = state.awaiting(conn, limit=None)
        return PlatformAwaitingOut(
            items=[
                PlatformAwaitingItemOut(
                    security_id=i.security_id,
                    ticker=i.ticker,
                    name=i.name,
                    fact_type=i.fact_type,
                    state=i.state.state.value,
                    candidate=_candidate(i.candidate),
                    value=(
                        PlatformAppliedValueOut(**_value_fields(i.state.value))
                        if i.state.value is not None
                        else None
                    ),
                )
                for i in items[:limit]
            ],
            total=len(items),
        )
    finally:
        conn.rollback()


def _aged_out(aged: state.AgedValue | None) -> PlatformAgedValueOut | None:
    if aged is None:
        return None
    return PlatformAgedValueOut(
        value=PlatformAppliedValueOut(**_value_fields(aged.value)),
        age_days=aged.age_days,
        limit_days=aged.limit_days,
        stale_reason=aged.stale_reason,
    )


def _queue_value(item: state.AwaitingItem | None) -> PlatformQueueValueOut | None:
    if item is None:
        return None
    value = item.state.value
    return PlatformQueueValueOut(
        state=item.state.state.value,
        candidate=_candidate(item.candidate),
        value=PlatformAppliedValueOut(**_value_fields(value)) if value is not None else None,
    )


@dataclass(frozen=True)
class _QueueRow:
    """One company of the queue: its waiting candidates (``awaiting``, None = none waits), its open flags from users
    (``open_flags``) and its open audit findings (``open_findings``; None = none). ``waiting_since`` is the oldest of
    them all (the W5 plan's Q6), a finding on a value since replaced only when nothing else waits.
    """

    security_id: UUID
    ticker: str | None
    name: str | None
    awaiting: state.AwaitingCompany | None
    open_flags: flags.OpenFlags | None
    aged: state.AgedValue | None = None
    open_findings: flags.OpenFlags | None = None
    # its open share-count audit findings on a value since replaced (``flags.audit_findings_by_company``): listed in
    # their own quiet section, never owed
    superseded: tuple[flags.SupersededFinding, ...] = ()

    @property
    def shares(self) -> state.AwaitingItem | None:
        return self.awaiting.shares if self.awaiting is not None else None

    @property
    def waiting_since(self) -> datetime:
        since = [self.awaiting.waiting_since] if self.awaiting is not None else []
        if self.open_flags is not None:
            since.append(self.open_flags.oldest_opened_at)
        if self.open_findings is not None:
            since.append(self.open_findings.oldest_opened_at)
        if self.aged is not None:
            since.append(self.aged.since)
        # a finding on a value since replaced is not owed, so it never sets the wait; a company listed for nothing
        # else waits since its oldest such finding
        return min(since or [f.opened_at for f in self.superseded])


def _queue_rows(conn: psycopg.Connection) -> list[_QueueRow]:
    """Every company waiting for the steward: a waiting candidate (``state.awaiting_companies``) OR an open flag
    from a user or an open audit finding (``flags.open_by_company``, one grouped statement), unioned by company. A
    flag-only company's ticker and name come from ONE master read (made even when there is none, so the statement
    count never varies). Its audit findings are split by ``flags.audit_findings_by_company`` (one read, then a fixed
    number when there is any): ``open_findings`` counts those on the share count shown today (and any other value),
    ``superseded`` lists those on a value since replaced.
    """
    companies = {c.security_id: c for c in state.awaiting_companies(conn)}
    open_flags = flags.open_by_company(conn)
    findings = flags.audit_findings_by_company(conn)
    aged = state.aged_share_counts(conn)
    names = repo.companies(
        conn, [sid for sid in dict.fromkeys([*open_flags, *aged]) if sid not in companies]
    )
    rows = []
    for sid in dict.fromkeys([*companies, *open_flags, *aged]):
        c = companies.get(sid)
        master = names.get(sid) or {}
        by_origin = open_flags.get(sid) or flags.OpenByOrigin()
        found = findings.get(sid) or flags.AuditFindings()
        rows.append(
            _QueueRow(
                security_id=sid,
                ticker=c.ticker if c is not None else master.get("ticker"),
                name=c.name if c is not None else master.get("name"),
                awaiting=c,
                open_flags=by_origin.user,
                aged=aged.get(sid),
                open_findings=found.current,
                superseded=found.superseded,
            )
        )
    return rows


class _Desc:
    """Reverse-order wrapper for sort keys so one tuple key handles mixed asc/desc fields."""

    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value

    def __lt__(self, other: _Desc) -> bool:
        return other.value < self.value

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Desc) and self.value == other.value


def _queue_sort_key(
    row: _QueueRow,
    cards: CardCount,
    since: datetime,
    *,
    sort: QueueSort,
    order: QueueOrder,
    cap: float | None = None,
) -> tuple[Any, ...]:
    """The queue's sort key: pen-only companies always last; then ``sort`` in ``order`` (blanks/nulls last for
    ``ticker`` and ``name``; ``waiting`` ``desc`` = longest wait = oldest ``since`` first; ``size`` by the
    approximate market cap ``cap``, an unknown cap last either way); then deterministic tie-breakers ending in the
    security id."""
    sid = str(row.security_id)
    if sort == "size":
        return (
            cards.pen_only,
            cap is None,
            (cap if order == "asc" else _Desc(cap)) if cap is not None else 0,
            -cards.cards,
            since,
            sid,
        )
    if sort == "cards":
        return (cards.pen_only, -cards.cards if order == "desc" else cards.cards, since, sid)
    if sort == "ticker":
        ticker = (row.ticker or "").strip().upper()
        return (
            cards.pen_only,
            not ticker,
            _Desc(ticker) if order == "desc" else ticker,
            -cards.cards,
            since,
            sid,
        )
    if sort == "name":
        name = (row.name or "").strip().lower()
        ticker = (row.ticker or "").strip().upper()
        return (
            cards.pen_only,
            not name,
            _Desc(name) if order == "desc" else name,
            not ticker,
            ticker,
            sid,
        )
    # sort == "waiting": desc = longest wait (oldest since) first; asc = shortest wait (newest since) first
    return (
        cards.pen_only,
        since if order == "desc" else _Desc(since),
        -cards.cards,
        sid,
    )


def _queue_order(
    rows: list[tuple[_QueueRow, CardCount, datetime]],
    *,
    sort: QueueSort = "cards",
    order: QueueOrder | None = None,
    caps: Mapping[UUID, CapCell] | None = None,
) -> list[tuple[_QueueRow, CardCount, datetime]]:
    """Order queue rows: pen-only companies last (B5 (a)), then ``sort`` in ``order`` (or the sort's natural
    default: ``cards`` desc, ``waiting`` desc = longest wait first, ``ticker`` asc, ``name`` asc, ``size`` asc =
    smallest cap first), then total tie-breakers ending in the security id. A company on no live card counts 0
    cards, not pen-only; a company not in ``caps`` has an unknown cap.
    """
    resolved = order or _QUEUE_SORT_DEFAULT[sort]
    caps = caps or {}

    def key(t: tuple[_QueueRow, CardCount, datetime]) -> tuple[Any, ...]:
        cell = caps.get(t[0].security_id)
        cap = cell.value if cell is not None else None
        return _queue_sort_key(t[0], t[1], t[2], sort=sort, order=resolved, cap=cap)

    return sorted(rows, key=key)


def _has_flag(item: state.AwaitingItem | None, flag: str) -> bool:
    """A waiting value carries ``flag``: one of its candidate's flags, or ``newer-filing`` when the candidate is
    pending beside a value shown."""
    if item is None:
        return False
    if flag == NEWER_FILING_FLAG and item.state.value is not None:
        return True
    return flag in (item.candidate.get("flags") or ())


def _section_items(row: _QueueRow, section: QueueSection) -> list[state.AwaitingItem | None]:
    aw = row.awaiting
    shares = aw.shares if aw is not None else None
    cash = aw.cash_burn if aw is not None else None
    if section == "cash_burn":
        return [cash]
    if section in ("shares_outstanding", "facts"):
        return [shares]
    return [shares, cash]


# which value a flag or a finding is about, for the sections: cash and burn, or anything else (the share count, and
# any other value type a flag may carry: it lists with the share count's, never nowhere)
ValueKey = Literal["not_cash", "cash_burn"]


def _open_on(o: flags.OpenFlags | None, value: ValueKey) -> int:
    """How many of the open flags ``o`` (users' or findings) are on cash and burn, or on anything else."""
    if o is None:
        return 0
    return o.not_cash if value == "not_cash" else o.cash_burn


def _oldest_on(o: flags.OpenFlags | None, value: ValueKey) -> datetime | None:
    """When the oldest of the open flags ``o`` on one value was raised; None when none is on it."""
    if o is None or _open_on(o, value) == 0:
        return None
    return o.oldest_not_cash if value == "not_cash" else o.oldest_cash_burn


def _flagged_on(row: _QueueRow, value: ValueKey) -> bool:
    """An open flag from a user or an open audit finding on one value of the company."""
    return _open_on(row.open_flags, value) > 0 or _open_on(row.open_findings, value) > 0


def _in_section(row: _QueueRow, section: QueueSection, flag: str | None) -> bool:
    """A flag from a user or an audit finding lists under the value it is about: ``cash_burn`` the cash and burn's,
    ``user_flags`` and ``audit_findings`` (and ``facts``) every other one (the share count's, and any other value
    type, so no flag is left in no section)."""
    if section == "user_flags":
        return _open_on(row.open_flags, "not_cash") > 0
    if section == "audit_findings":
        return _open_on(row.open_findings, "not_cash") > 0
    if section == "superseded_findings":
        return bool(row.superseded)
    if section == "all" and flag is None:
        return True
    aged = row.aged is not None and section in ("all", "shares_outstanding", "facts")
    if flag == PAST_AGE_LIMIT:
        return aged
    items = _section_items(row, section)
    if flag is None:
        if section == "facts" and _flagged_on(row, "not_cash"):
            return True
        if section == "cash_burn" and _flagged_on(row, "cash_burn"):
            return True
        return aged or any(i is not None for i in items)
    return any(_has_flag(i, flag) for i in items)


def _section_waiting_since(row: _QueueRow, section: QueueSection) -> datetime:
    """The wait of one section: ``all`` the company's oldest of everything; else that section's own (a flag or a
    finding counts in the section of the value it is about)."""
    if section == "all":
        return row.waiting_since
    if section == "user_flags":
        since = [_oldest_on(row.open_flags, "not_cash")]
    elif section == "audit_findings":
        since = [_oldest_on(row.open_findings, "not_cash")]
    elif section == "superseded_findings":
        since = [f.opened_at for f in row.superseded]
    else:
        (item,) = _section_items(row, section)
        since = [item.candidate["recorded_at"] if item is not None else None]
        if section != "cash_burn":
            since.append(row.aged.since if row.aged is not None else None)
        if section in ("facts", "cash_burn"):
            value: ValueKey = "cash_burn" if section == "cash_burn" else "not_cash"
            since += [_oldest_on(row.open_flags, value), _oldest_on(row.open_findings, value)]
    known = [d for d in since if d is not None]
    assert known
    return min(known)


def _flag_counts(
    rows: list[_QueueRow], value: Literal["cash_burn", "shares"]
) -> list[PlatformQueueFlagCountOut]:
    counts: Counter[str] = Counter()
    for r in rows:
        if value == "shares" and r.aged is not None:
            counts[PAST_AGE_LIMIT] += 1
        item = getattr(r.awaiting, value) if r.awaiting is not None else None
        if item is None:
            continue
        found = set(item.candidate.get("flags") or ())
        if item.state.value is not None:
            found.add(NEWER_FILING_FLAG)
        counts.update(found)
    return [
        PlatformQueueFlagCountOut(flag=f, count=n)
        for f, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]


def _queue_counts(
    ordered: list[tuple[_QueueRow, CardCount]],
) -> tuple[PlatformQueueSectionCountsOut, PlatformQueueFlagCountsOut]:
    """The sections' and flags' counts over the whole queue, companies only in a Discovered pen left out."""
    rows = [r for r, n in ordered if not n.pen_only]

    def count(section: QueueSection) -> int:
        return sum(1 for r in rows if _in_section(r, section, None))

    return (
        PlatformQueueSectionCountsOut(
            facts=count("facts"),
            user_flags=count("user_flags"),
            audit_findings=count("audit_findings"),
            cash_burn=count("cash_burn"),
            shares_outstanding=count("shares_outstanding"),
        ),
        PlatformQueueFlagCountsOut(
            cash_burn=_flag_counts(rows, "cash_burn"),
            shares_outstanding=_flag_counts(rows, "shares"),
        ),
    )


def _audit_must_see_owed(conn: psycopg.Connection) -> tuple[set[UUID], int]:
    """The companies the share-count audit's stored run says may show a wrong number and that are owed there
    (``audit_artifact.OpenRow.owed``), and how many values that list shows (``open_must_see``). Empty with no
    readable stored run (no statement then); otherwise a fixed number of batched reads."""
    stored = audit_artifact.read()
    if stored.state != audit_artifact.OK:
        return set(), 0
    rows = audit_artifact.open_must_see(conn, stored.rows("must_see"))
    return {o.security_id for o in rows if o.owed}, len(rows)


def _superseded_out(f: flags.SupersededFinding) -> PlatformSupersededFindingOut:
    """One superseded finding on the wire: when it was raised, the version it was about and the value shown now."""
    return PlatformSupersededFindingOut(
        opened_at=f.opened_at,
        seen_value=(
            PlatformVersionOut(**_value_fields(f.seen), set_aside=bool(f.seen.get("set_aside")))
            if f.seen is not None
            else None
        ),
        shown_value=(
            PlatformAppliedValueOut(**_value_fields(f.shown)) if f.shown is not None else None
        ),
    )


def _cap_fields(cell: CapCell | None) -> dict[str, Any]:
    """An item's ``cap_usd`` / ``cap_tier``, both None when the cap is unknown, and then ``cap_gap`` / ``cap_note``
    why (both None when no cap was computed: ``cell`` None)."""
    if cell is None:
        return {"cap_usd": None, "cap_tier": None, "cap_gap": None, "cap_note": None}
    if cell.value is None or cell.tier is None:
        return {"cap_usd": None, "cap_tier": None, "cap_gap": cell.gap, "cap_note": cell.note}
    return {"cap_usd": cell.value, "cap_tier": cell.tier.value, "cap_gap": None, "cap_note": None}


@router.get("/queue", response_model=PlatformQueueOut)
def list_queue(
    limit: int = Query(QUEUE_LIMIT_DEFAULT, ge=1, le=QUEUE_LIMIT_MAX),
    offset: int = Query(0, ge=0, le=QUEUE_OFFSET_MAX),
    pen: Literal["after", "only", "exclude"] = Query("after"),
    section: QueueSection = Query("all"),
    flag: str | None = Query(None, min_length=1, max_length=64, pattern=r"^[a-z0-9-]+$"),
    sort: QueueSort = Query("cards"),
    order: QueueOrder | None = Query(None),
    size_group: QueueSizeGroup = Query("all"),
    conn: psycopg.Connection = Depends(get_conn),
) -> PlatformQueueOut:
    """THE STEWARD'S QUEUE: one row per company with a share count or cash/burn waiting for you (the same open
    flagged candidates as ``/awaiting``), with an open flag from a user (``open_flags``, a number only; W5c), with
    an open share-count audit finding (``open_findings``, a number only; 0228; one on a count since replaced is listed
    in ``superseded_findings`` instead, with the value it was about and the value shown now, never owed), or with a
    share count shown past the age limit (``aged_shares``, flag ``past-age-limit``, steward W3: the value stays
    shown; it waits for a newer count), with how
    many live cards hold it across every workspace (a number only). Order: companies only in a Discovered pen always
    last; then ``sort`` (``cards`` default, ``ticker``, ``name``, ``waiting`` or ``size``) in ``order`` (``asc`` /
    ``desc``; omitted uses the sort's natural default: ``cards`` desc = most cards first, ``waiting`` desc = longest
    wait first, ``ticker`` / ``name`` asc with blanks last, ``size`` asc = smallest approximate market cap first, an
    unknown cap last either way). ``pen``: ``after`` (default) lists the pen-only companies after the rest, ``only``
    lists only them, ``exclude`` leaves them out. ``section``: ``all`` (default) every company, ``facts`` every
    company waiting on anything but cash and burn (each once), or only those waiting on ``user_flags``,
    ``audit_findings``, ``cash_burn`` or ``shares_outstanding``; ``superseded_findings`` the companies whose open
    share-count audit finding is on a value since replaced (not owed, never in ``facts``); a company waiting on two sections is in both, and
    its ``waiting_since`` (and the wait that orders it) is that section's own. A flag from a user or an audit
    finding lists in the section of the value it is about: on cash and burn under ``cash_burn``, on anything else
    (the share count, or any other value type) under ``user_flags`` / ``audit_findings`` (and ``facts``). ``flag``: only the companies whose
    waiting value in the section carries that flag slug (``newer-filing`` = a newer filing waits beside the value
    shown; ``past-age-limit`` = the share count shown is past the age limit); not with ``user_flags``,
    ``audit_findings`` or ``superseded_findings``. ``size_group``: ``all`` (default), ``small_caps`` (nano, micro and small caps and every
    UNKNOWN cap, so nothing unknown is folded away) or ``rest`` (mid and large caps); on ``section=cash_burn`` and
    ``section=all`` each item carries ``cap_usd`` and ``cap_tier``, computed in one batched read: for the whole
    section when ``sort=size`` or a ``size_group`` needs them, else for the page alone. On every other section both
    are null (no cap is computed: a size sort or group there reads every cap as unknown). ``offset`` / ``limit`` cut
    the page (``limit`` 1-200, ``offset``
    0-100,000); ``total`` and ``pen_only_total`` count every company in the section, flag and size group, whatever
    the page and ``pen``. ``section_counts`` and ``flag_counts`` count the companies not only in a pen across the
    whole queue (with a ``size_group``, ``flag_counts`` count that group of the section: a pill's number is the rows
    it lists); ``size_counts`` those of the section and flag per size group, on a size request only (else null).
    ``section_counts.audit_must_see`` counts the share-count audit's owed must-see values (``GET
    /admin/share-audit``), and ``facts`` counts each of those companies once; ``audit_must_see_listed`` every value
    that list shows.
    **422** a parameter out of bounds, or ``flag`` with ``section=user_flags``, ``audit_findings`` or
    ``superseded_findings``.
    Read-only."""
    if section in ("user_flags", "audit_findings", "superseded_findings") and flag is not None:
        raise RequestValidationError(
            [
                {
                    "type": "value_error",
                    "loc": ("query", "flag"),
                    "msg": f"flag does not apply to section {section}",
                }
            ]
        )
    try:
        companies = _queue_rows(conn)
        counts = card_counts(conn, [c.security_id for c in companies])
        # a company listed only for an aged share count is listed only while a card holds it (a meter shows it)
        pairs = [
            (c, counts.get(c.security_id, NO_CARDS))
            for c in companies
            if c.awaiting is not None
            or c.open_flags is not None
            or c.open_findings is not None
            or c.superseded
            or c.security_id in counts
        ]
        section_counts, flag_counts = _queue_counts(pairs)
        # the quiet fold lists every company with a finding on a replaced value, a pen-only one too: nothing in it is
        # owed, so nothing in it is folded away
        section_counts.superseded_findings = sum(1 for r, _n in pairs if r.superseded)
        # the share-count audit's owed must-see values (its stored run, read through the database: no open finding on
        # the value shown, the value unchanged), each company owed ONCE: ``facts`` adds the ones not already in it
        must_see, listed = _audit_must_see_owed(conn)
        section_counts.audit_must_see = len(must_see)
        section_counts.audit_must_see_listed = listed
        in_facts = {
            r.security_id for r, n in pairs if not n.pen_only and _in_section(r, "facts", None)
        }
        section_counts.facts += len(must_see - in_facts)
        whole_section = [(r, n) for r, n in pairs if _in_section(r, section, None)]
        in_section = [(r, n) for r, n in whole_section if _in_section(r, section, flag)]
        day = market_today()
        # the approximate market caps, in ONE batched read either way (a fixed number of statements): of the whole
        # section when the size sort or a size group needs them before the page is cut, else of the page alone.
        # Only the sections that show a cap (``cash_burn``, and ``all``) compute one; any other section makes the
        # same reads over no company, so its caps are unknown and the statement count does not move
        capped = section in _CAPPED_SECTIONS
        sized = sort == "size" or size_group != "all"
        caps = (
            live_caps(conn, [r.security_id for r, _n in whole_section] if capped else [], asof=day)
            if sized
            else {}
        )

        def rest(sid: UUID) -> bool:
            cell = caps.get(sid)
            return cell is not None and cell.tier in _REST_TIERS

        size_counts = (
            PlatformQueueSizeCountsOut(
                small_caps=sum(
                    1 for r, n in in_section if not n.pen_only and not rest(r.security_id)
                ),
                rest=sum(1 for r, n in in_section if not n.pen_only and rest(r.security_id)),
            )
            if sized
            else None
        )
        if size_group != "all":

            def in_group(r: _QueueRow) -> bool:
                return rest(r.security_id) == (size_group == "rest")

            in_section = [(r, n) for r, n in in_section if in_group(r)]
            # a size-grouped card's pills count that group of the section only (whatever ``flag``), so a pill's
            # number is the rows a click on it lists
            flag_counts = _queue_counts([(r, n) for r, n in whole_section if in_group(r)])[1]
        # (row, cards, the section's wait): the rows of the section, flag and size group, in the requested order
        picked = _queue_order(
            [(r, n, _section_waiting_since(r, section)) for r, n in in_section],
            sort=sort,
            order=order,
            caps=caps,
        )
        pen_only_total = sum(1 for _, n, _w in picked if n.pen_only)
        total = len(picked)
        if pen == "only":
            picked = [t for t in picked if t[1].pen_only]
        elif pen == "exclude":
            picked = [t for t in picked if not t[1].pen_only]
        page = picked[offset : offset + limit]
        if not sized:
            caps = live_caps(
                conn, [c.security_id for c, _n, _w in page] if capped else [], asof=day
            )
        # the page's vendor evidence: the share-count states (one batched read) and the splits, readings and
        # filing searches (three)
        threshold = _threshold()
        vendor = vendor_evidence.for_page(
            conn, [c.security_id for c, _n, _w in page], today=day, threshold_pct=threshold
        )
        return PlatformQueueOut(
            items=[
                PlatformQueueItemOut(
                    security_id=c.security_id,
                    ticker=c.ticker,
                    name=c.name,
                    cards=n.cards,
                    pen_only=n.pen_only,
                    waiting_since=since,
                    shares=_queue_value(c.awaiting.shares) if c.awaiting is not None else None,
                    cash_burn=(
                        _queue_value(c.awaiting.cash_burn) if c.awaiting is not None else None
                    ),
                    open_flags=c.open_flags.count if c.open_flags is not None else 0,
                    open_findings=c.open_findings.count if c.open_findings is not None else 0,
                    open_flags_cash_burn=_open_on(c.open_flags, "cash_burn"),
                    open_findings_cash_burn=_open_on(c.open_findings, "cash_burn"),
                    superseded_findings=[_superseded_out(f) for f in c.superseded],
                    aged_shares=_aged_out(c.aged),
                    vendor_check=_vendor_check(vendor.get(c.security_id), threshold),
                    **_cap_fields(caps.get(c.security_id)),
                )
                for c, n, since in page
            ],
            total=total,
            pen_only_total=pen_only_total,
            section_counts=section_counts,
            flag_counts=flag_counts,
            size_counts=size_counts,
        )
    finally:
        conn.rollback()


# --- Fact Coverage -----------------------------------------------------------------------------------------------


def _on(open_flags: flags.OpenFlags | None, fact_type: str) -> int:
    if open_flags is None:
        return 0
    return open_flags.shares if fact_type == "shares_outstanding" else open_flags.cash_burn


@dataclass(frozen=True)
class _CoverageRow:
    """One company of the coverage read: its card count and its two derived states."""

    security_id: UUID
    ticker: str | None
    name: str | None
    cards: CardCount
    states: Mapping[str, DerivedState]
    open_flags: flags.OpenFlags | None
    open_findings: flags.OpenFlags | None = None

    def flags_on(self, fact_type: str) -> int:
        """Open flags from users on one value."""
        return _on(self.open_flags, fact_type)

    def findings_on(self, fact_type: str) -> int:
        """Open audit findings on one value."""
        return _on(self.open_findings, fact_type)

    def age_days(self, fact_type: str, day: date) -> int | None:
        shown = self.states[fact_type].meter_value
        return (day - shown["valid_from"]).days if shown is not None else None


def _coverage_rows(conn: psycopg.Connection, day: date) -> list[_CoverageRow]:
    """Every company on at least one live card with both states, in a FIXED number of statements whatever the
    set's size: the card counts (one, counts only), the master's ticker and name (one), ``read_states`` once per
    value type for all ids (never a loop over companies), the open flags (one grouped statement) and the open audit
    findings (``flags.audit_findings_by_company``, the queue's own split: one read, then a fixed number when there is
    any). ``open_findings`` counts only the findings NOT on a value since replaced (``flags.is_replaced``), as the
    Audit findings card does.
    """
    counts = live_card_counts(conn)
    ids = list(counts)
    names = repo.companies(conn, ids)
    by_type = {ft: state.read_states(conn, ids, ft, asof=day) for ft in FACT_TYPES}
    open_flags = flags.open_by_company(conn, ids)
    findings = flags.audit_findings_by_company(conn, ids)
    rows = []
    for sid in ids:
        master = names.get(sid) or {}
        by_origin = open_flags.get(sid) or flags.OpenByOrigin()
        found = findings.get(sid) or flags.AuditFindings()
        rows.append(
            _CoverageRow(
                security_id=sid,
                ticker=master.get("ticker"),
                name=master.get("name"),
                cards=counts[sid],
                states={ft: by_type[ft][sid] for ft in FACT_TYPES},
                open_flags=by_origin.user,
                open_findings=found.current,
            )
        )
    return rows


def _coverage_matches(st: DerivedState, wanted: CoverageState) -> bool:
    if wanted == "pending":
        return st.pending is not None
    return st.state.value == wanted


def _coverage_counts(rows: list[_CoverageRow], fact_type: str) -> PlatformCoverageStateCountsOut:
    by_state = Counter(r.states[fact_type].state for r in rows)
    return PlatformCoverageStateCountsOut(
        no_value=by_state[ValueState.NO_VALUE],
        from_filing=by_state[ValueState.FROM_FILING],
        awaiting_steward=by_state[ValueState.AWAITING_STEWARD],
        verified=by_state[ValueState.VERIFIED],
        pending=sum(1 for r in rows if r.states[fact_type].pending is not None),
        open_flags=sum(1 for r in rows if r.flags_on(fact_type) > 0),
        open_findings=sum(1 for r in rows if r.findings_on(fact_type) > 0),
    )


def _coverage_sort_key(
    row: _CoverageRow, day: date, *, sort: CoverageSort, order: QueueOrder
) -> tuple[Any, ...]:
    """Pen-only companies always last (the queue's rule); then ``sort`` in ``order`` with blanks last (a blank
    ticker or name, a value with no age); then the card count, the ticker and the id, so the order is total.
    """
    sid = str(row.security_id)
    ticker = (row.ticker or "").strip().upper()
    tail = (-row.cards.cards, not ticker, ticker, sid)

    def directed(value: Any) -> Any:
        return _Desc(value) if order == "desc" else value

    if sort == "ticker":
        return (row.cards.pen_only, not ticker, directed(ticker), sid)
    if sort == "name":
        name = (row.name or "").strip().lower()
        return (row.cards.pen_only, not name, directed(name), not ticker, ticker, sid)
    if sort in ("shares_age", "cash_burn_age"):
        age = row.age_days("shares_outstanding" if sort == "shares_age" else "cash_burn", day)
        return (row.cards.pen_only, age is None, directed(age if age is not None else 0), *tail)
    if sort == "open_flags":
        n = sum(row.flags_on(ft) for ft in FACT_TYPES)
        return (row.cards.pen_only, directed(n), *tail)
    return (row.cards.pen_only, directed(row.cards.cards), not ticker, ticker, sid)


def _coverage_value(row: _CoverageRow, fact_type: str, day: date) -> PlatformCoverageValueOut:
    st = row.states[fact_type]
    shown = st.meter_value
    return PlatformCoverageValueOut(
        state=st.state.value,
        reason=st.reason,
        pending=st.pending is not None,
        pinned=st.pinned,
        ratifier=st.ratifier,
        ratified_by=(shown.get("ratified_by") or "auto") if shown is not None else None,
        valid_from=shown["valid_from"] if shown is not None else None,
        age_days=row.age_days(fact_type, day),
        open_flags=row.flags_on(fact_type),
        open_findings=row.findings_on(fact_type),
    )


@router.get("/coverage", response_model=PlatformCoverageOut)
def list_coverage(
    limit: int = Query(QUEUE_LIMIT_DEFAULT, ge=1, le=QUEUE_LIMIT_MAX),
    offset: int = Query(0, ge=0, le=QUEUE_OFFSET_MAX),
    state_filter: CoverageState | None = Query(None, alias="state"),
    value: CoverageValue = Query("any"),
    sort: CoverageSort = Query("cards"),
    order: QueueOrder | None = Query(None),
    conn: psycopg.Connection = Depends(get_conn),
) -> PlatformCoverageOut:
    """FACT COVERAGE: where the shared facts stand, one row per company on at least one live card in any workspace
    (``cards`` is a number only: never a card, a workspace or a user). Per value (share count, cash and burn): its
    ``state`` (``no_value`` with its ``reason``, ``from_filing``, ``awaiting_steward``, ``verified``), whether a
    newer candidate is ``pending`` beside the value shown, who set the value, its age in days and the number of
    open user flags on it. ``state`` keeps only the companies with a value in that state (``pending`` = a newer
    candidate waits); ``value`` says which value the filter reads (``any`` default: either one). ``sort``:
    ``cards`` (default), ``ticker``, ``name``, ``shares_age``, ``cash_burn_age`` or ``open_flags``, in ``order``
    (``asc`` / ``desc``; omitted = most cards, oldest value and most flags first, tickers and names A to Z);
    companies only in a Discovered pen are always last and blanks sort last. ``offset`` / ``limit`` cut the page
    (``limit`` 1-200, ``offset`` 0-100,000); ``total`` counts the companies the filter keeps and ``totals`` the
    states over every company on a live card, whatever the filter and the page. Computed on each read, never
    cached. **422** a parameter out of bounds. Read-only."""
    try:
        day = market_today()
        rows = _coverage_rows(conn, day)
        totals = PlatformCoverageTotalsOut(
            companies=len(rows),
            pen_only=sum(1 for r in rows if r.cards.pen_only),
            shares_outstanding=_coverage_counts(rows, "shares_outstanding"),
            cash_burn=_coverage_counts(rows, "cash_burn"),
        )
        if state_filter is not None:
            types = FACT_TYPES if value == "any" else (value,)
            rows = [
                r
                for r in rows
                if any(_coverage_matches(r.states[ft], state_filter) for ft in types)
            ]
        resolved = order or _COVERAGE_SORT_DEFAULT[sort]
        rows.sort(key=lambda r: _coverage_sort_key(r, day, sort=sort, order=resolved))
        return PlatformCoverageOut(
            items=[
                PlatformCoverageItemOut(
                    security_id=r.security_id,
                    ticker=r.ticker,
                    name=r.name,
                    cards=r.cards.cards,
                    pen_only=r.cards.pen_only,
                    shares=_coverage_value(r, "shares_outstanding", day),
                    cash_burn=_coverage_value(r, "cash_burn", day),
                )
                for r in rows[offset : offset + limit]
            ],
            total=len(rows),
            totals=totals,
            market_day=day,
        )
    finally:
        conn.rollback()


@router.get("/vendor-disagrees", response_model=VendorDisagreesOut)
def list_vendor_disagrees(
    limit: int = Query(QUEUE_LIMIT_DEFAULT, ge=1, le=QUEUE_LIMIT_MAX),
    offset: int = Query(0, ge=0, le=QUEUE_OFFSET_MAX),
    conn: psycopg.Connection = Depends(get_conn),
) -> VendorDisagreesOut:
    """MASSIVE.COM DISAGREES: every company whose share count shown differs from Massive.com's latest stored reading
    by more than the threshold, largest absolute gap first (then ticker), each with the reading and both
    comparisons (the count shown, and the candidate awaiting you when one waits with a count). Steward evidence
    only: it never says which side is right (the vendor follows the same filings and can be the stale one), and it
    never saves, changes or approves a value. The header counts every company with a share count shown: how many
    agree, differ, are not comparable, have no vendor count and were never read, with the oldest and newest read
    day and the threshold used. Computed on each read from the stored readings and the values shown: nothing is
    cached and nothing is written, the vendor is not asked, and a company leaves the list the moment its value is
    fixed. ``offset`` / ``limit`` cut the page (``limit`` 1-200, ``offset`` 0-100,000); ``total`` counts all that
    differ. **422** a parameter out of bounds. Read-only."""
    try:
        day = market_today()
        threshold = _threshold()
        found = vendor_evidence.disagreements(conn, today=day, threshold_pct=threshold)
        return VendorDisagreesOut(
            items=[
                VendorDisagreeItemOut(
                    security_id=d.security_id,
                    ticker=d.ticker,
                    name=d.name,
                    vendor_check=_vendor_check(d.evidence, threshold),
                )
                for d in found.rows[offset : offset + limit]
            ],
            total=len(found.rows),
            shown=found.shown,
            agrees=found.agrees,
            differs=found.differs,
            not_comparable=found.not_comparable,
            no_vendor_count=found.no_vendor_count,
            never_read=found.never_read,
            oldest_read_on=found.oldest_read_on,
            newest_read_on=found.newest_read_on,
            threshold_pct=threshold,
            market_day=day,
        )
    finally:
        conn.rollback()


@router.post("/flags/{flag_id}/close", response_model=CompanyValuesOut)
def close_flag(
    flag_id: UUID,
    body: PlatformFlagCloseIn,
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
) -> CompanyValuesOut:
    """CLOSE an open flag from a user, or an open audit finding, stamped with your email. ``fixed``: name the
    approve or correct that fixed it (``decision_id``: this company's, this value's, not undone, recorded at or after
    the flag was opened, and not the decision of the value the flag saw; checked under the company write lock, so an
    undo cannot slip in between); ``kept``: the value stands, and ``note`` (required) says why. On a user's flag the
    user reads the outcome and the note; on an audit finding the note (required either way, at least 20 characters)
    is for the record, and the next audit lists it with the value it kept. No Slack message. Undo with
    ``POST .../flags/{id}/reopen``. Answers the company's new state. **404** unknown flag; **409** already closed (or
    withdrawn), a decision that is not a standing approve or correct of this company's value made for this flag, or
    the company is busy; **422** ``kept`` with a blank note or a decision, ``fixed`` with no decision, an audit
    finding's note under 20 characters, a note over 2,000 characters."""
    wait_s = get_settings().ingest_lock_request_wait_s
    return _flag_act(
        conn,
        user,
        lambda: flags.steward_close(
            conn,
            flag_id,
            outcome=body.outcome,
            note=body.note,
            decision_id=body.decision_id,
            by=user.email,
            wait_s=wait_s,
        ),
    )


@router.post("/flags/{flag_id}/reopen", response_model=CompanyValuesOut)
def reopen_flag(
    flag_id: UUID,
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
) -> CompanyValuesOut:
    """REOPEN a flag or an audit finding you closed (the close's inverse, decision B3 (a)): a NEW open row naming
    it, with the same raiser, origin, value, note and what was current, stamped with your email; the closed one stays
    in the history as it was. No body. No Slack message; the user's allowance is untouched. Answers the company's
    new state. **404** unknown flag; **409** the flag is open, already reopened, withdrawn by its user, or a newer
    open flag (or finding) of the same raiser is on the value."""

    def act() -> Mapping[str, Any]:
        try:
            row = flags.reopen(conn, flag_id, reopened_by=user.email)
            conn.commit()
            return row
        except BaseException:
            conn.rollback()
            raise

    return _flag_act(conn, user, act)


@router.get("/{security_id}", response_model=CompanyValuesOut)
def get_company_values(
    security_id: UUID,
    flags_offset: int = Query(0, ge=0, le=FLAGS_CLOSED_OFFSET_MAX),
    flags_limit: int = Query(FLAGS_CLOSED_LIMIT_DEFAULT, ge=1, le=FLAGS_CLOSED_LIMIT_MAX),
    findings_offset: int = Query(0, ge=0, le=FLAGS_CLOSED_OFFSET_MAX),
    findings_limit: int = Query(FLAGS_CLOSED_LIMIT_DEFAULT, ge=1, le=FLAGS_CLOSED_LIMIT_MAX),
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
) -> CompanyValuesOut:
    """The company's share count and cash/burn: each value's state, every stored version (with ``set_aside``),
    the newest candidates and decisions, the pin, its users' flags (``flags``: every open one, and the page of
    closed ones that ``flags_offset`` (0-100,000) / ``flags_limit`` (1-100, default 20) cut, newest closed first)
    and its share-count audit findings (``findings``, paged the same way by ``findings_offset`` /
    ``findings_limit``). **404** unknown company; **422** a parameter out of bounds. Read-only."""
    return _read(
        conn,
        security_id,
        user,
        flags_offset=flags_offset,
        flags_limit=flags_limit,
        findings_offset=findings_offset,
        findings_limit=findings_limit,
    )


@router.post("/candidates/{candidate_id}/approve", response_model=CompanyValuesOut)
def approve_candidate(
    candidate_id: UUID,
    body: PlatformApproveIn,
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
) -> CompanyValuesOut:
    """APPROVE a flagged candidate: its own value (filing, date, ADS fields) becomes the company's value, stamped
    with your email, and the candidate is closed; your ``note`` (required) is stored on the decision. A share count
    keeps the candidate's filing and acceptance (else a filing on file that states the count on its date), so history
    views count it from that filing, never from the click unless no filing on file states it. Undo with
    ``POST .../decisions/{id}/undo``. **404** unknown candidate; **409** already decided, a value with a later date is
    shown (the detail names it), or the company is busy; **422** a note missing or under 20 characters, a "nothing"
    candidate, a flag without a complete value, or a date after today.
    """
    return _act(
        conn, user, lambda: steward.approve(conn, candidate_id, by=user.email, note=body.note)
    )


@router.post("/{security_id}/correct", response_model=CompanyValuesOut)
def correct_value(
    security_id: UUID,
    body: PlatformCorrectIn,
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
) -> CompanyValuesOut:
    """FIX the company's value by hand (the Admin page's Fix; the action is ``correct``), citing the filing
    (``source_ref``) and the date the filing states the value as of (``event_date``), stamped with your email
    (``source`` ``ratified``), with your ``note`` (required) on the decision. It is written only when it will be shown: dated on or after the value shown and not
    after today (approved decision D1 (a)). With ``candidate_id`` it also closes that candidate. A share count counts
    on history views from the candidate's filing when it keeps the candidate's count and date, else from a filing on
    file that states the count on that date (a companyfacts cover row, or the cited filing's own cover), else from
    the save: late, never early. Undo with ``POST .../decisions/{id}/undo``. **404** unknown company or candidate; **409** a value
    with a later date is shown (the detail names its date and filing), the candidate is decided or not this
    company's, or the company is busy; **422** a note missing or under 20 characters, a date after today, an ADS ratio without the status ``known`` (or a
    ``terminated`` status without its date), a ratio read day without ``known``, a share basis before the count's
    date, a
    currency that is not an ISO code, or an investment part below zero or above the cash.
    """
    if isinstance(body, PlatformCorrectSharesIn):
        values: dict[str, Any] = {
            "shares": body.shares,
            "ads_ratio": body.ads_ratio,
            "ads_ratio_status": body.ads_ratio_status,
            "ads_ratio_changes_on": body.ads_ratio_changes_on,
            "ads_ratio_read_on": body.ads_ratio_read_on,
            "count_basis_date": body.count_basis_date,
        }
    else:
        values = {
            "cash_usd": body.cash_usd,
            "quarterly_burn_usd": body.quarterly_burn_usd,
            "currency": body.currency,
            "investments_usd": body.investments_usd,
            "ytd_quarterly_burn_usd": body.ytd_quarterly_burn_usd,
            "ytd_burn_days": body.ytd_burn_days,
        }
    return _act(
        conn,
        user,
        lambda: steward.correct(
            conn,
            security_id,
            body.fact_type,
            values,
            source_ref=body.source_ref,
            event_date=body.event_date,
            note=body.note,
            candidate_id=body.candidate_id,
            by=user.email,
        ),
    )


@router.post("/candidates/{candidate_id}/dismiss", response_model=CompanyValuesOut)
def dismiss_candidate(
    candidate_id: UUID,
    body: PlatformDismissIn,
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
) -> CompanyValuesOut:
    """DISMISS a candidate with a reason (required): it is closed; the value is unchanged. Undo with
    ``POST .../decisions/{id}/undo``. **404** unknown candidate; **409** already decided, or the company is busy;
    **422** a blank reason."""
    return _act(
        conn,
        user,
        lambda: steward.dismiss(conn, candidate_id, by=user.email, reason=body.reason),
    )


@router.post("/decisions/{decision_id}/undo", response_model=CompanyValuesOut)
def undo_decision(
    decision_id: UUID,
    body: PlatformUndoIn | None = Body(default=None),
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
) -> CompanyValuesOut:
    """UNDO an approve, correct or dismiss: the value it wrote is set aside (every read falls back to the value
    before) and its candidate is open again. Nothing is deleted. **404** unknown decision; **409** the decision is
    itself an undo (make a new decision), it is already undone, or the company is busy."""
    reason = body.reason if body else None
    return _act(conn, user, lambda: steward.undo(conn, decision_id, by=user.email, reason=reason))


@router.post("/{security_id}/pin", response_model=CompanyValuesOut)
def pin_value(
    security_id: UUID,
    body: PlatformPinIn,
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
) -> CompanyValuesOut:
    """PIN a value: from now on a newer clean filing value waits for you as a flagged candidate instead of being
    applied. Undo with ``/unpin``. **404** unknown company; **409** already pinned, or the company is busy.
    """
    return _act(
        conn,
        user,
        lambda: steward.pin(conn, security_id, body.fact_type, by=user.email, note=body.note),
    )


@router.post("/{security_id}/unpin", response_model=CompanyValuesOut)
def unpin_value(
    security_id: UUID,
    body: PlatformPinIn,
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
) -> CompanyValuesOut:
    """UNPIN a value (the pin's inverse): a newer clean filing value is applied again. **404** unknown company;
    **409** not pinned, or the company is busy."""
    return _act(
        conn,
        user,
        lambda: steward.unpin(conn, security_id, body.fact_type, by=user.email, note=body.note),
    )


# --- extract now (W4d) -------------------------------------------------------------------------------------------

# Attempts the gate reads to say why the company is (or is not) due: enough for any retry streak.
_GATE_ATTEMPTS = 20


def _work_item(conn: psycopg.Connection, sec: Security, cik: str, kind: str) -> extraction.WorkItem:
    """The company as ``extract_one`` takes it. ``reason`` / ``note`` are the gate's own answer (``extract_one``
    reads neither: a steward's click runs whether or not the company is due); a company the gate says is not due
    carries ``retry`` with the note ``steward click (<the gate's note>)``, since ``WorkItem`` has no steward
    reason. The inputs key is the stored filing index's, as the work list builds it; ``extract_one`` replaces it
    with the one the submissions index gives once it has read that."""
    security_id = sec.id
    now = datetime.now(timezone.utc)
    s = get_settings()
    filings = extraction.filings_from_rows(
        extraction_repo.periodic_filings(conn, [security_id]).get(security_id, [])
    )
    attempts = [
        extraction.AttemptRow(a["status"], a["inputs_key"], a["recorded_at"], a["run_kind"])
        for a in extraction_repo.latest_attempts(
            conn, [security_id], per_company=_GATE_ATTEMPTS
        ).get(security_id, [])
    ]
    due = extraction.due(
        attempts,
        filings,
        cik=cik,
        now=now,
        hold_h=s.platform_extraction_hold_h,
        retry_max=s.platform_extraction_retry_max,
    )
    count = card_counts(conn, [security_id]).get(security_id, NO_CARDS)
    return extraction.WorkItem(
        security_id=security_id,
        ticker=sec.ticker,
        cik=cik,
        instrument_kind=kind,
        cards=count.cards,
        pen_only=count.pen_only,
        reason=due.reason or "retry",
        note=due.note if due.reason else f"steward click ({due.note})",
        inputs_key=extraction.inputs_key(cik, [f for f in filings if f.public_at <= now]),
    )


def _extract_value(
    conn: psycopg.Connection, result: extraction.AttemptResult, fact_type: str
) -> PlatformExtractValueOut:
    """One value type's outcome of the attempt, in the summary's words."""
    if result.status == "error":
        return PlatformExtractValueOut(outcome="failed", reason=result.error)
    if result.status == "skipped":
        return PlatformExtractValueOut(outcome="skipped", reason=result.detail)
    o: MachineOutcome | None = result.outcomes.get(fact_type)
    if o is None:  # pragma: no cover - the writer answers both types on every done attempt
        return PlatformExtractValueOut(outcome="failed", reason="no outcome recorded")
    reason = None
    if o.reason == "nothing_found" and o.candidate_id is not None:
        cand = repo.candidate(conn, o.candidate_id)
        reason = cand.get("reason") if cand is not None else None
    return PlatformExtractValueOut(
        outcome=o.reason,
        reason=reason,
        written=o.written,
        fact_id=o.fact_id,
        candidate_id=o.candidate_id,
        decided_action=o.decided_action,
    )


@router.post("/{security_id}/extract", response_model=PlatformExtractOut)
def extract_now(
    security_id: UUID,
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
    client: EdgarClient = Depends(get_platform_sec_client),
) -> PlatformExtractOut:
    """EXTRACT NOW: read this company's latest SEC filings and hand the result to the machine writer, through
    background extraction's own per-company step (``platform_values.extraction.extract_one``, ``run_kind``
    ``steward``). No body. The step fetches FIRST with the company free (the submissions index, then the
    extraction, cache first, on the recurring client), only then takes the company lock to write, and appends
    exactly one attempt row (``platform_extraction_attempt``), whatever the outcome.

    Per value type, the machine writer's usual rule: a clean value from a filing newer than the value shown is
    applied (even over a verified value, unless the company is pinned: then it waits for you); a flagged value and
    a "nothing found" are recorded as candidates; a value already on file writes nothing. ``attempt`` says what
    happened per type; ``company`` is the company's values after it, with the new attempt first in ``attempts``.

    **An extraction failure is not an error status**: SEC unreachable, a document missing, no SEC User-Agent set:
    the answer is 200 with ``attempt.status`` ``error`` and its one-line reason (the attempt row is the record;
    nothing else is written, so a value awaiting you still waits). **404** unknown company, or a company with no
    CIK (nothing fetched); **409** another writer held the company for the whole wait (one ``busy`` attempt row,
    no value written); **422** a fund (its share count is not extracted). Steward only.
    """
    try:
        sec = master.get(conn, security_id, tenant_id=DATA_TENANT_ID)
        if sec is None:
            raise fail(
                404, PLATFORM_VALUE_NOT_FOUND, LookupError(f"no company {security_id}"), user=user
            )
        if not sec.cik:
            raise fail(404, PLATFORM_VALUE_NO_CIK, LookupError("no CIK"), user=user)
        kind = sec.instrument_kind or "equity"
        if not extraction.extractable({"instrument_kind": kind}):
            raise fail(422, PLATFORM_VALUE_FUND, ValueError(f"instrument_kind={kind}"), user=user)
        item = _work_item(conn, sec, sec.cik, kind)
    finally:
        conn.rollback()  # end the read: no transaction stays open across the SEC call
    wait_s = get_settings().ingest_lock_request_wait_s
    result = extraction.extract_one(conn, item, client=client, wait_s=wait_s, run_kind="steward")
    if result.status == "busy":
        raise fail(409, COMPANY_BUSY, CompanyLockBusy(security_id, None, wait_s), user=user)
    attempt = PlatformExtractAttemptOut(
        attempt_id=result.attempt_id,
        status=result.status,  # done, error or skipped: busy answered 409 above
        error=result.error,
        detail=result.detail,
        live_fetches=result.live_fetches,
        shares=_extract_value(conn, result, "shares_outstanding"),
        cash_burn=_extract_value(conn, result, "cash_burn"),
    )
    return PlatformExtractOut(attempt=attempt, company=_read(conn, security_id, user))
