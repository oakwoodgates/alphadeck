"""The scoring-fact extraction candidate model.

An ``ExtractedFact`` is what the filing parser produces per scoring fact, never a persisted fact.
Its tier: ``AUTO`` reproduces the value from companyfacts; ``FLAG`` carries the raw value, a
detected risk and the located passage for a person to ratify; ``HUMAN`` (purity) is located only,
never auto-valued. Nothing here persists.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum

from pydantic import Field

from domain.base import DomainModel


class Tier(StrEnum):
    AUTO = "auto"  # reproduces the value (companyfacts) — pre-fill, confirm-and-go
    FLAG = "flag"  # raw value + a detected risk + a located passage — operator ratifies
    HUMAN = "human"  # interpretation-bound (purity) — located only, NEVER auto-valued


class LocatedPassage(DomainModel):
    """A deterministically-retrieved passage that backs a fact — the evidence put in front of the operator
    (or, later, S5). Retrieval only: a keyword/section match, never a model's reading."""

    kind: str  # "cash-flow" | "cover" | "balance-sheet" | "segment" | "business-description"
    source_ref: str  # the filing URL the excerpt came from
    anchor: str  # the keyword / heading that matched
    excerpt: str  # the surrounding text (deterministic window)
    # The anchor match's character offset in the cleaned filing text, recorded for audit and never
    # filtered on: a real cover can sit deep behind the inline-XBRL context block. None on older
    # passages.
    offset: int | None = None


# The sign of ``quarterly_burn_usd``, defined ONCE here. Every producer agrees: the periodic extractor
# (``ingest.edgar.extract._cash_burn``: ``burn = -operating_cash_flow``) and the annual runway path
# (``ingest.edgar.annual_runway``: negative OCF -> a POSITIVE quarterly burn) emit it, the ``cash_burn`` writer
# (``ingest.cash_burn``) stores it as given and the runway meter (``workbench.scoring._runway``) reads ``<= 0``
# as cash-generative. The read-only agent tools copy this sentence into their descriptions.
QUARTERLY_BURN_SIGN = (
    "quarterly_burn_usd is positive when the company consumed cash in operations over the quarter; "
    "zero or negative means cash-generative"
)


class ExtractedFact(DomainModel):
    """One candidate scoring fact for a security, with its tier, raw value(s), located evidence, and flags.
    The shape mirrors the three ``ingest_*`` writers: shares -> ``value``; cash_burn -> ``cash_usd`` +
    ``quarterly_burn_usd``; revenue_mix (purity) -> no value (HUMAN)."""

    fact_type: str  # "revenue_mix" | "shares_outstanding" | "cash_burn"
    tier: Tier
    source: str  # the provenance kind the ingest_* will store ("10-q" | "10-q-cover" | "10-k-segment" | ...)
    source_ref: str  # the filing URL
    event_date: date  # the filing period / cover date -> the fact's valid_from (no lookahead)
    note: str = ""  # the composition / derivation -> ingest_*.note
    # raw figures — None for HUMAN (purity) and for any value the extractor would only LOCATE, not parse
    value: float | None = None  # shares_outstanding
    cash_usd: float | None = None  # cash_burn
    quarterly_burn_usd: float | None = (
        None  # cash_burn; sign: see QUARTERLY_BURN_SIGN (positive = cash consumed)
    )
    # The statement's own ISO currency. On the annual-statements runway path a foreign filer's
    # ``*_usd`` fields carry values in this currency (the runway ratio stays currency-correct). It
    # is established from the companyfacts unit that reproduces the figures, else the header's
    # explicit markers (a bare "$" is not USD); None = unread, flagged ``currency-unread``. Display
    # only: never converted to USD, never a scoring input.
    statement_currency: str | None = None  # cash_burn
    # The investment part already inside ``cash_usd``: short-term investments plus the long-term
    # marketable securities counted, on the cash date. None = no investment tag on the cash date
    # (never a fake 0). Stored on the candidate and the fact (``investments_usd``).
    investments_usd: float | None = None  # cash_burn
    # One observed condition, one label (a flag is evidence, invariant 6). A flag marks an exception
    # needing judgment; composition (a cleanly derived quarter, the marketable-securities basis)
    # rides the note as provenance, never a flag: a flag true of nearly every filer carries no
    # information.
    # shares -> "dual-class" | "stale-cover" | "no-companyfacts"
    #           | "cover-after-filing" (a cover count dated after its own filing was refused; on any
    #             tier)
    #           | "companyfacts-behind" (the filing's own inline-XBRL cover count, newer than
    #             companyfacts' newest cover row, is offered)
    #           | beside "dual-class", the class weighting (``ingest.edgar.class_economics``):
    #             "class-economics-unread" / "class-economics-conflict" (the filing's words do not
    #             decide a class, or decide it two ways: NO value) | "class-weighted" (a fraction or
    #             a conversion ratio applied) | "class-zero-by-denial" (a class weighted 0 only by a
    #             sentence denying it dividends and liquidation rights: offered, never AUTO) |
    #             "eps-base-disagrees" (the weighted count is outside the tolerance of the EPS share
    #             base) | "eps-base-unscaled" (the base is tagged without its scale) |
    #             "class-weight-unconfirmed" (the base cannot tell the weighting from another choice
    #             of classes). "class-outside-eps" is retired: stored candidates keep it
    #           | on an annual cover, the statements check (``ingest.edgar.cover_statements``):
    #             "statements-agree" (the statements confirm the cover: the annual rule's second
    #             source) | "statement-net-offered" (the cover is the issued count; the statements'
    #             outstanding count is offered) | "statements-disagree" (a gap they do not explain:
    #             NO value) | "cover-unconfirmed" (no statement figure, or a later companyfacts
    #             cover count) | "cover-includes-nonoutstanding" (the cover's words include
    #             treasury, own, unvested, escrow or reserved shares: NO value unless the net is
    #             offered) | "cover-tags-disagree" (printed classes do not sum to the cover's tag:
    #             NO value) | "statement-count-conflict" (two statement figures for one class)
    #             | "statement-class-not-on-cover" (the statements count a lettered class the
    #             cover does not name)
    #           | each count's own date (``ingest.edgar.cover_dates``): "date-from-filing-day" (the
    #             filing date) | "count-date-ambiguous" (a sentence's dates cannot be paired with
    #             its counts) | "count-undated" (a bare count, no statement agreeing: its date is
    #             provisional) | "cover-date-disagrees" (a printed date and a tag's date differ:
    #             the print is used)
    #           | a newer tagged 6-K (``ingest.edgar.interim_6k``, source "interim-6k"):
    #             "interim-6k" always | "interim-issued-only" / "interim-count-unlocated" /
    #             "interim-classes-differ" / "interim-after-filing" (NO value) | on the annual
    #             candidate, "interim-unread"
    #             | "ads-ratio-stale" (the 6-K's own text states another ADS ratio, or one it cannot
    #             settle: the ratio is unread)
    #           | "count-basis-unread" (the cover says post-split but names no readable split date;
    #             also raised by ``platform_values.basis`` when the named date matches no live
    #             split)
    #           | "count-basis-open" (raised by ``platform_values.basis``: no filing dates the
    #             count's basis while a live split falls after its date; a candidate, never applied)
    #           | "no-current-sec-count" (older than ``shares_max_age_days``: NO value)
    # cash   ->"ytd-raw" | "possible-one-time" | "stale-cash"
    #           | "cash-tags-disagree" (two same-dated balance-sheet cash tags contradict each
    #             other)
    #           | "investments-unreconciled" (cash + short-term investments miss the combined line
    #             beyond the tolerance, or an unsplit debt-securities total is unconfirmed: quoted,
    #             NOT counted)
    #           | "investments-off-date" (an investment tag sits on a newer balance sheet, not the
    #             cash date)
    #           | "investments-unconfirmed" (a counted investment is tagged only in a deferred-tax
    #             table: quoted, not counted)
    #           | "burn-span" (the burn's span is outside quarterly_span_min_days to
    #             quarterly_span_max_days: offered as found)
    #           | "burn-off-period" (the burn does not end on the cited filing's period of report)
    #           | "cash-after-period" (the cash is dated after the cited period; an older date is
    #             "stale-cash")
    #           | "companyfacts-behind" (companyfacts ends before the cited period: the filing's own
    #             inline-XBRL rows are read beside it)
    #           | "ytd-derived-across-filings" (a same-tag year to date starting a few days off is
    #             subtracted)
    #           | "ytd-derived-across-tags" (a continuing-operations year to date minus the plain
    #             total's, only when no discontinued component exists and the tags agree)
    #           | "no-companyfacts" | "no-cashflow-column" | "no-cash-instant"  (missing data: value
    #             None)
    # annual cash (``annual-statements``, always FLAG):
    #           "annual-statements" | "unit-scale-unread" | "column-ambiguous" | "stale-runway"
    #           | "currency-unread" (the currency could not be established; statement_currency None)
    #           | "currency-mismatch" (companyfacts reproduces the figures in one currency, the
    #             header names another; the reproducing unit is used)
    #           | "convenience-column" (a translated US$ column is printed beside the figure and
    #             companyfacts did not confirm which column was read)
    #           | "figures-disagree" (companyfacts has a row on the statement's date and none
    #             reproduces the statement figure at its printed precision)
    #           | "table-unverified" (every candidate table looked like a parent-only, subsidiary or
    #             segment breakdown and companyfacts reproduced none)
    #           | "cash-unread" (the cash row's value could not be read, or no readable row is
    #             followed by an operating cash flow total in the same statement set)
    #           | "investments-unconfirmed" (a deposits or investments row beside the cash row was
    #             NOT counted; quoted in the note with its amount and share of cash)
    #           | "cash-row-ambiguous" (two unrestricted cash rows with different figures and
    #             companyfacts reproducing neither, or a row not told from restricted cash: no cash)
    #           | "operating-total-ambiguous" (two operating-activities rows with different figures:
    #             no burn)
    #           | "discontinued-operations" (a continuing- or discontinued-operations operating cash
    #             flow differs from the figure read; the figure is kept)
    # any value read from a successor issuer's predecessor
    # (``ingest.edgar.extract.from_predecessor``): "predecessor-filing" (the company has no periodic
    # filing of its own yet; never AUTO)
    flags: list[str] = Field(default_factory=list)
    located_passages: list[LocatedPassage] = Field(default_factory=list)
    # How an unverified value estimate was produced, when present (``"llm_proposed"``: the grounded
    # purity seam). None = no estimate. Display-only provenance; it never makes the value a fact.
    estimate_source: str | None = None
    # The ADS ratio for an annual-cover shares candidate: ordinary shares per ADS. The cover states
    # ordinary shares while the price feed carries the ADS price, so the ratio scales the market-cap
    # derivation, never the count. ``ads_ratio_status``: "known" (a ratio N>=1 read from the filing)
    # | "unread" (ADR evidence but no defensible ratio: the cap is suppressed, never guessed 1:1)
    # | None (no ADR evidence: 1:1).
    ads_ratio: int | None = None
    ads_ratio_status: str | None = None
    # ``ads_shares_per_ads`` is the exact ratio in force on the count's date (a fraction allowed;
    # ``ads_ratio`` is set only when it is a whole number >= 1). ``ads_ratio_changes_on`` is the
    # date of a ratio change the filing states after the count's date (status "known") or of the ADR
    # termination (status "terminated": prices 1:1 from that day). The cap reads both through
    # ``domain.ads.ads_divisor``.
    ads_shares_per_ads: float | None = None
    ads_ratio_changes_on: date | None = None
    # ``ads_ratio_read_on`` = the filing date of the filing that stated the ratio (a later ratio
    # change withholds the cap). ``count_basis_date`` = the day whose share basis the count is
    # stated on, set only when the located cover passage says post-split and names the split's date;
    # the cap scales from it.
    ads_ratio_read_on: date | None = None
    count_basis_date: date | None = None
    # The burn pace (``domain.burn_pace``), cash_burn on the quarterly path only.
    # ``ytd_quarterly_burn_usd`` = the year to date ending on the burn's end, scaled to one quarter
    # (positive = burning); ``ytd_burn_days`` its span; None when there is no separate year to date.
    # ``pace_caveat`` = one plain sentence when the quarter is far off that pace, else None: a
    # caveat, never a flag; never stored.
    ytd_quarterly_burn_usd: float | None = None
    ytd_burn_days: int | None = None
    pace_caveat: str | None = None


class ExtractionResult(DomainModel):
    """The extract endpoint's envelope (Retrieval Slice 1): the candidates plus an HONEST reason when
    there are none. The three empty states are DISTINCT (interaction #2 — "we couldn't read it" must
    never masquerade as "there is nothing"; the old bare ``[]`` + the FE's *"nothing to extract or
    ratify here"* copy was false for 44 of the 48 dark names):

    - ``facts`` non-empty → covered. For an annual-cover name that is SHARES ONLY — cash + purity are
      still not covered for it (the FE says so rather than implying the data doesn't exist).
    - ``empty_reason="no-annual-filing"`` → no 10-K/10-Q AND no 20-F/40-F: genuinely nothing on EDGAR
      the extractor can read (SKHY, a brand-new F-1/DRS listing). The only case where "nothing to
      extract" is true.
    - ``empty_reason="cover-not-located"`` → an annual filing EXISTS but its cover instruction could
      not be matched: the name is UNREAD, not empty — it stays a visible candidate for the next
      pass, and companyfacts alone is deliberately NOT served (a fact without its located passage
      would break the no-passage-no-fact contract).

    ``runway_empty_reason`` (Retrieval Slice A) is the RUNWAY leg's own honest state for an annual
    filer whose filing exists but yielded no cash_burn candidate — kept SEPARATE from ``empty_reason``
    because the shares leg usually still emits (facts non-empty), and the three states must stay
    distinct (interaction #2):

    - ``"cash-generative"`` → operating cash flow is positive: a STATE, not a gap — no runway applies
      and none is computed (a finite number here would be bogus).
    - ``"financials-in-exhibit"`` → a BURNING name whose financial statements were found in NEITHER
      the main document NOR any EX-99 exhibit the bounded scan read (Retrieval Slice A-2 hunts the
      exhibits by content signature — both statement rows — before this reason fires): deferred,
      never a companyfacts-only number (no passage → no fact).
    - ``"exhibit-ambiguous"`` → MORE THAN ONE exhibit carries the statement signature (Slice A-2's
      fail-closed rule): deferred rather than guessed — a wrong statement source is the runway
      analog of a confident-wrong cover match.
    - ``"statements-not-located"`` → neither the statements nor a companyfacts sign could be read:
      unread, not empty.
    """

    facts: list[ExtractedFact] = Field(default_factory=list)
    empty_reason: str | None = None  # "no-annual-filing" | "cover-not-located" | None
    # "cash-generative" | "financials-in-exhibit" | "exhibit-ambiguous" | "statements-not-located"
    # | None (covered, or a domestic 10-Q/10-K name — the periodic path never sets it)
    runway_empty_reason: str | None = None
