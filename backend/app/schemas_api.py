from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from annotated_types import MaxLen
from pydantic import BaseModel, ConfigDict, Field

from backtest.manifest import BacktestManifest
from backtest.pooled import PooledReport
from domain.call import CallCard, KeyState, MemberCall, TriggerRef
from domain.enums import (
    BusinessSupersector,
    BusinessType,
    CatalystType,
    Grade,
    InstrumentKind,
    Kind,
    State,
    TermTier,
    Verdict,
)
from domain.extraction import ExtractedFact, LocatedPassage
from domain.links import HttpUrlOut
from domain.settings import get_settings
from domain.signal import Provenance
from domain.text_types import (
    BASKET_MAX,
    CATALYSTS_MAX,
    EXCLUSIONS_MAX,
    EXPLAIN_FLAGS_MAX,
    EXPLAIN_PASSAGES_MAX,
    IDENTITY_OVERRIDES_MAX,
    KILL_CRITERIA_MAX,
    SEEDS_MAX,
    SEGMENTS_MAX,
    SURFACED_TERMS_MAX,
    TERMS_MAX,
    AdsRatio,
    BurnDays,
    CatalystDate,
    CatalystLabel,
    CikIn,
    CurrencyCode,
    DecisionAmount,
    EmailIn,
    Excerpt,
    FiniteFloat,
    Line,
    MixPct,
    Money,
    MoneyPart,
    Narrative,
    OpaqueState,
    PasswordIn,
    Prose,
    RequestDate,
    Shares,
    Term,
    TickerIn,
    UrlText,
)
from domain.thesis import (
    BasketMember,
    Catalyst,
    Evidence,
    ExcludedName,
    KillCriterion,
    Position,
    Segment,
    TermSetEntry,
    Thesis,
)
from domain.workbench import ScoredFigure, ScoredMember
from scoreboard.schema import EpisodeOperator, OperatorSpan, ScoredEpisode, ThesisRecord
from signals.display.base import DisplaySignal
from workbench.chain_draft import ResolvedPlacement, ResolvedSegment

# The request input limits live in ``domain.text_types`` (security hardening PR 3): every REQUEST model below uses
# them; no response model and no domain model does (stored data is never held to a request limit). ``TickerIn``
# (PR 1a) is re-exported from there.

# API response contracts — the WIRE shape, kept distinct from domain/ so the frontend's generated TS
# types follow the API, not the domain schema. The one real transform vs. the domain CallCard: each
# provenance ref resolves to a clickable EDGAR URL (a presentation concern, not a domain one).

_FILING_SOURCES = frozenset({"form4", "8-k"})  # provenance sources that map to an EDGAR filing


def _is_accession(ref: str) -> bool:
    parts = ref.split("-")
    return len(parts) == 3 and all(p.isdigit() for p in parts)


def edgar_url(source: str, ref: str, cik: str | None) -> str | None:
    """Resolve a filing provenance ref to its EDGAR filing-index page, built from the ISSUER ``cik``
    (off security_master) — NOT the accession's prefix, which is the filing AGENT's CIK and only
    coincides with the issuer for some filers. Non-filing refs (e.g. price) or an unknown issuer
    CIK -> None.
    """
    if source in _FILING_SOURCES and cik and _is_accession(ref):
        nodash = ref.replace("-", "")
        return f"{get_settings().sec_archives_base}/{int(cik)}/{nodash}/{ref}-index.htm"
    return None


class ProvenanceOut(BaseModel):
    source: str
    ref: str
    # resolved clickable link (None when not resolvable, or when it is not a safe http(s) URL)
    url: HttpUrlOut = None
    detail: dict[str, Any] = {}


class TriggerRefOut(BaseModel):
    label: str
    kind: Kind
    grade: Grade | None = None
    event_date: date | None = None  # the trigger's fire/event date (SignalEvent.asof)
    # the name this trigger fired on — attributes it in a multi-name basket
    ticker: str | None = None
    sources: list[ProvenanceOut] = []
    # V2 W6c (R9, operator decision N8 (a)): where a catalyst trigger came from, COMPUTED for the response from the
    # recorded provenance (never stored on the card): "operator" = the card's own counting catalyst entry (a
    # member entry, or the theme conviction = a whole-card entry), "platform" = platform data; None = not a catalyst
    origin: Literal["platform", "operator"] | None = None


# the provenance source of a card's own counting catalyst entry (``signals.thesis_catalyst.OPERATOR_SOURCE``)
_OPERATOR_SOURCE = "thesis_catalyst"


def trigger_origin(t: TriggerRef) -> Literal["platform", "operator"] | None:
    """Where a trigger came from (V2 W6c, R9), derived from what the card records: a theme conviction is the card's
    whole-card entry (operator); a catalyst is the operator's when its FIRST source (the one that counted) is a
    thesis-catalyst entry, else platform data (a muted "also live" source never decides it); any other kind:
    None."""
    if t.kind is Kind.THEME_CONVICTION:
        return "operator"
    if t.kind is Kind.CATALYST:
        if t.sources and t.sources[0].source == _OPERATOR_SOURCE:
            return "operator"
        return "platform"
    return None


def _provenance_out(p: Provenance, cik: str | None) -> ProvenanceOut:
    """One provenance ref -> its wire form, resolving the clickable EDGAR URL from the issuer ``cik``. The
    single place ProvenanceOut is built (reused by the trigger/risk-signal + scored-figure mappers).

    A card's own catalyst entry (``thesis_catalyst``, V2 W6c) cites a link or an SEC accession: a link goes out as
    is (``HttpUrlOut`` drops anything that is not a safe http(s) URL), an accession resolves to its EDGAR filing
    index like a Form 4's.
    """
    url = edgar_url(p.source, p.ref, cik)
    if p.source == _OPERATOR_SOURCE:
        if _is_accession(p.ref):
            url = edgar_url("8-k", p.ref, cik)
        else:
            url = p.ref
    return ProvenanceOut(
        source=p.source,
        ref=p.ref,
        url=url,
        detail=p.detail,
    )


def _trigger_out(
    t: TriggerRef, ciks: Mapping[UUID, str | None], tickers: Mapping[UUID, str | None]
) -> TriggerRefOut:
    return TriggerRefOut(
        label=t.label,
        kind=t.kind,
        grade=t.grade,
        event_date=t.event_date,
        ticker=tickers.get(t.security_id),
        sources=[_provenance_out(p, ciks.get(t.security_id)) for p in t.sources],
        origin=trigger_origin(t),
    )


class MemberCallOut(BaseModel):
    """One basket member's call in the per-member ranked menu (M5 Part A). `armed_members` is ranked
    (the headline is [0]); `watch_members` are confirmation-only ("moving, no conviction yet")."""

    security_id: UUID
    ticker: str | None = None
    verdict: Verdict | None = None
    conviction_grade: Grade | None = None
    confirmation_grade: Grade | None = None
    entry_grade: Grade | None = None
    confidence: float | None = None
    exit_by: date | None = None  # the liveness/hold horizon = the "runway" the ranking uses
    arm_until: date | None = None
    # the HOLD clock closing (exit_by runway below the dial; ranks below fresh) — the UI labels it "hold
    # clock closing". Wire name kept `lapsing` (renaming would break the contract + every recorded card).
    lapsing: bool = False
    # the ENTRY window closing (Q14): armed + few trading sessions left through arm_until — the UI labels
    # it "entry window closing". Display/timing context only, never a call input (#4).
    entry_window_closing: bool = False
    theme_armed: bool = (
        False  # armed via the THEME-conviction fallback (M5b), not its own conviction
    )
    triggers: list[TriggerRefOut] = []

    @classmethod
    def from_member(
        cls, m: MemberCall, ciks: Mapping[UUID, str | None], tickers: Mapping[UUID, str | None]
    ) -> "MemberCallOut":
        return cls(
            security_id=m.security_id,
            ticker=tickers.get(m.security_id),
            verdict=m.verdict,
            conviction_grade=m.conviction_grade,
            confirmation_grade=m.confirmation_grade,
            entry_grade=m.entry_grade,
            confidence=m.confidence,
            exit_by=m.exit_by,
            arm_until=m.arm_until,
            lapsing=m.lapsing,
            entry_window_closing=m.entry_window_closing,
            theme_armed=m.theme_armed,
            triggers=[_trigger_out(t, ciks, tickers) for t in m.triggers],
        )


class CallCardResponse(BaseModel):
    """The CallCard as served — the domain card plus resolved provenance URLs."""

    thesis_id: UUID
    asof: date
    state: State
    verdict: Verdict
    conviction_grade: Grade | None = None
    confirmation_grade: Grade | None = None  # core = volume-backed, flip = momentum-only
    entry_grade: Grade | None = None
    armed_security_id: UUID | None = None
    expression: str
    exit_by: date | None = None
    arm_until: date | None = None
    catalyst_surface: list[Catalyst] = []
    confidence: float | None = None  # the Armed card's bar; None for a not-yet card (§7)
    key_conviction: KeyState
    key_confirmation: KeyState
    triggers_fired: list[TriggerRefOut] = []
    risk_signals: list[TriggerRefOut] = []
    missing: list[str] = []
    counter_case: str = ""
    safe_sleeve: str | None = None
    armed_members: list[MemberCallOut] = []  # ranked; the headline is [0]
    watch_members: list[MemberCallOut] = []  # confirmation-only ("moving, no conviction yet")

    @classmethod
    def from_card(
        cls,
        card: CallCard,
        cik_for: Mapping[UUID, str | None] | None = None,
        ticker_for: Mapping[UUID, str | None] | None = None,
    ) -> "CallCardResponse":
        ciks = cik_for or {}
        tickers = ticker_for or {}
        return cls(
            thesis_id=card.thesis_id,
            asof=card.asof,
            state=card.state,
            verdict=card.verdict,
            conviction_grade=card.conviction_grade,
            confirmation_grade=card.confirmation_grade,
            entry_grade=card.entry_grade,
            armed_security_id=card.armed_security_id,
            expression=card.expression,
            exit_by=card.exit_by,
            arm_until=card.arm_until,
            catalyst_surface=list(card.catalyst_surface),
            confidence=card.confidence,
            key_conviction=card.key_conviction,
            key_confirmation=card.key_confirmation,
            triggers_fired=[_trigger_out(t, ciks, tickers) for t in card.triggers_fired],
            risk_signals=[_trigger_out(r, ciks, tickers) for r in card.risk_signals],
            missing=list(card.missing),
            counter_case=card.counter_case,
            safe_sleeve=card.safe_sleeve,
            armed_members=[MemberCallOut.from_member(m, ciks, tickers) for m in card.armed_members],
            watch_members=[MemberCallOut.from_member(m, ciks, tickers) for m in card.watch_members],
        )


class BoardCallsResponse(BaseModel):
    """Batched live/cached CallCards for the Board's active theses at one as-of date."""

    asof: date
    calls: list[CallCardResponse]
    missing_ids: list[UUID] = Field(default_factory=list)


class RecordedTriggerOut(BaseModel):
    """One entry trigger the recorded card fired, cut to its identity (the sources stay on the live call)."""

    ticker: str | None = None
    kind: Kind
    label: str
    grade: Grade | None = None
    event_date: date | None = None


class RecordedCallSummary(BaseModel):
    """The nightly RECORD in effect for a thesis at the list's ``asof``: the ``calls`` row with the greatest
    ``(asof, seq)`` on or before it, cut to its decision fields. ``record_asof`` is that row's own night (earlier
    than the list's ``asof`` when the pass wrote no row for it); ``reconstructed`` = a ``pipeline.backfill`` row
    (reported, never scored); ``recorded_at`` = when our store wrote it (bookkeeping, not the history clock).
    Every value is copied from the recorded card; ``armed_ticker`` resolves ``armed_security_id`` through the
    master, like the live call. ``confidence`` is setup strength: an experimental relative indicator, not a
    probability."""

    record_asof: date
    seq: int
    reconstructed: bool
    recorded_at: datetime
    state: State
    verdict: Verdict
    conviction_grade: Grade | None = None
    confirmation_grade: Grade | None = None
    entry_grade: Grade | None = None
    confidence: float | None = None
    exit_by: date | None = None
    arm_until: date | None = None
    armed_security_id: UUID | None = None
    armed_ticker: str | None = None
    armed_count: int
    missing_count: int
    # the recorded card's ``triggers_fired`` (every one; ticker resolved through the master like the live call)
    triggers: list[RecordedTriggerOut] = []

    @classmethod
    def from_recorded(
        cls,
        *,
        record_asof: date,
        seq: int,
        reconstructed: bool,
        recorded_at: datetime,
        card: CallCard,
        tickers: Mapping[UUID, str | None],
    ) -> "RecordedCallSummary":
        return cls(
            record_asof=record_asof,
            seq=seq,
            reconstructed=reconstructed,
            recorded_at=recorded_at,
            state=card.state,
            verdict=card.verdict,
            conviction_grade=card.conviction_grade,
            confirmation_grade=card.confirmation_grade,
            entry_grade=card.entry_grade,
            confidence=card.confidence,
            exit_by=card.exit_by,
            arm_until=card.arm_until,
            armed_security_id=card.armed_security_id,
            armed_ticker=(
                tickers.get(card.armed_security_id) if card.armed_security_id is not None else None
            ),
            armed_count=len(card.armed_members),
            missing_count=len(card.missing),
            triggers=[
                RecordedTriggerOut(
                    ticker=tickers.get(t.security_id),
                    kind=t.kind,
                    label=t.label,
                    grade=t.grade,
                    event_date=t.event_date,
                )
                for t in card.triggers_fired
            ],
        )


class ThesisSummary(BaseModel):
    """Lightweight list item for the Board (the full thesis comes from GET /theses/{id})."""

    id: UUID
    name: str
    ticker: str | None = None  # None for a multi-name theme thesis; the Board shows a basket marker
    basket_size: int = 0
    narrative: str
    archived: bool = False  # archived = out of the default list + the cron's walk; restorable
    # a meta index card: none of its names count toward the call (it stays Incubating); reversible
    meta_index: bool = False
    # Present only on ``GET /theses?with_call=true&asof=``: the nightly record in effect at that as-of (``null`` =
    # no row on or before it). Absent otherwise (the routes serialize with ``exclude_unset``), so the default
    # list stays byte-identical.
    call: RecordedCallSummary | None = None

    @classmethod
    def from_thesis(cls, thesis: Thesis) -> "ThesisSummary":
        return cls(
            id=thesis.id,
            name=thesis.name,
            ticker=thesis.ticker,
            basket_size=len(thesis.basket),
            narrative=thesis.narrative,
            archived=thesis.archived_at is not None,
            meta_index=thesis.meta_index,
        )


class CountingMemberOut(BaseModel):
    """One company a counting catalyst entry names: its id and the ticker its basket row on this card carries."""

    security_id: UUID
    ticker: str | None = None


class CatalystCountingOut(BaseModel):
    """The CURRENT counting state of one calendar row (V2 W6b): the newest version of its entry in
    ``fact_thesis_catalyst``, switched on or off. Response-only, never recorded. ``entry_id`` is the calendar row's
    ``id``; a row with no entry has no item here (an ordinary calendar item). ``members`` empty = the whole card.
    ``counts_from`` is the night the entry counts from (the night it was switched on or its grade or names last
    changed; never the typed calendar date); ``saved_at`` is when this version was saved. Off (``counts`` false):
    the last statement, kept so the form re-opens filled."""

    entry_id: UUID
    counts: bool
    grade: Literal["core", "flip"]
    label: str
    members: list[CountingMemberOut] = []
    citation: str
    relevant_until: date | None = None
    counts_from: date
    saved_at: datetime


def catalyst_counting_out(t: Thesis, rows: list[dict[str, Any]]) -> list[CatalystCountingOut]:
    """The counting state of each calendar row on ``t``, in the calendar's order, from the store's newest versions
    (``thesis_catalyst_repo.current``). Entries whose row is no longer on the calendar (switched off, then removed)
    are left out: their versions stay in the store as history."""
    by_entry = {r["entry_id"]: r for r in rows}
    ticker_of: dict[UUID, str] = {}
    for m in t.basket:
        if m.security_id is not None:
            ticker_of.setdefault(m.security_id, m.ticker)
    out: list[CatalystCountingOut] = []
    for c in t.catalysts:
        r = by_entry.get(c.id)
        if r is None:
            continue
        out.append(
            CatalystCountingOut(
                entry_id=c.id,
                counts=r["counts"],
                grade=r["grade"],
                label=r["label"],
                members=[
                    CountingMemberOut(security_id=sid, ticker=ticker_of.get(sid))
                    for sid in sorted(r["security_ids"] or [], key=str)
                ],
                citation=r["citation"],
                relevant_until=r["relevant_until"],
                counts_from=r["valid_from"],
                saved_at=r["recorded_at"],
            )
        )
    return out


class TermRunOut(BaseModel):
    """What a term run (``POST .../terms``) did with the model-drafted terms; response-only, never stored.

    ``redrafted`` = the model answered and the drafted tier was re-rolled. Otherwise ``kept`` prior drafted
    terms were carried over unchanged and ``reason`` says why nothing was drafted (``model_unavailable`` or
    ``blank_narrative``), so a failed re-roll is visible instead of a shorter set (#9)."""

    redrafted: bool
    kept: int = 0
    reason: Literal["model_unavailable", "blank_narrative"] | None = None


class ThesisDetail(BaseModel):
    """The full thesis for the Cockpit — a wire model (no tenant_id) so generated FE types never bind
    to the domain Thesis. Sub-objects reuse the domain value types (no transform needed, like the
    catalyst surface on CallCardResponse)."""

    id: UUID
    parent_id: UUID | None = None
    name: str
    narrative: str
    ticker: str | None = None
    basket: list[BasketMember] = []
    segments: list[Segment] = []
    term_set: list[TermSetEntry] = []  # the persisted SIGNAL/BROAD discovery terms (read-only here)
    evidence: list[Evidence] = []
    catalysts: list[Catalyst] = []
    kill_criteria: list[KillCriterion] = []
    position: Position | None = None
    # the durable exclusion set (#7) — the editor seeds its grayed state from this; never a filter
    exclusions: list[ExcludedName] = []
    # a meta index card: none of its names count toward the call (written only by PUT /meta-index)
    meta_index: bool = False
    # V2 W6b: the current counting state of each calendar row that has one, keyed by ``entry_id`` = the row's
    # ``id``; additive, response-only, never recorded
    catalyst_counting: list[CatalystCountingOut] = []
    # set only by ``POST .../terms``: whether the drafted terms were re-rolled or kept (response-only)
    term_run: TermRunOut | None = None

    @classmethod
    def from_thesis(cls, t: Thesis, counting: list[dict[str, Any]] | None = None) -> "ThesisDetail":
        """``counting`` = the store's newest versions for ``t`` (``thesis_catalyst_repo.current``); every route
        that answers a ``ThesisDetail`` passes them."""
        return cls(
            id=t.id,
            parent_id=t.parent_id,
            name=t.name,
            narrative=t.narrative,
            ticker=t.ticker,
            basket=list(t.basket),
            segments=list(t.segments),
            term_set=list(t.term_set),
            evidence=list(t.evidence),
            catalysts=list(t.catalysts),
            kill_criteria=list(t.kill_criteria),
            position=t.position,
            exclusions=list(t.exclusions),
            meta_index=t.meta_index,
            catalyst_counting=catalyst_counting_out(t, counting or []),
        )


# --- Workbench (Slice 3) — the scored read + the promote payload ---


class ScoredFigureOut(BaseModel):
    """One meter/figure on the wire: the 0-4 pip (null = "—"/no data), the raw value, and the provenance
    chips ("behind the scores"). market_cap carries `value` only (pips null — a figure, not a meter).
    """

    pips: int | None = None
    value: float | None = None
    provenance: list[ProvenanceOut] = []


class ScoredMemberOut(BaseModel):
    """A basket member scored for the Workbench — the four meters + the market-cap figure + the fit label."""

    security_id: UUID
    ticker: str | None = None
    # Display identity, joined from the master on read (never promoted onto a BasketMember, #11): the
    # company NAME rides the scored row (a ticker-only list made the finalize pass a memory quiz), and
    # the enrichment strings give the rail its who-is-this context.
    name: str | None = None
    sector: str | None = None
    exchange: str | None = None
    category: str | None = None
    # WHERE the name is from — DERIVED ON READ by the master join (``identity_for`` -> ``resolve_origin``
    # over the stored 0028 locator ingredients; the raw ingredients stay OFF the wire). Display identity
    # like the block above: never promoted (#11), never a call input, never a number (#3). ``None`` =
    # un-enriched / unknown — the FE renders NOTHING (honest abstain, never a guessed origin).
    origin: str | None = None
    # WHETHER this is a §16-exempt foreign filer that files NO Form 4 — DERIVED ON READ the same way
    # (``identity_for`` -> ``foreign_filer_form`` over the stored 0031 ingredients; raw ingredients stay OFF
    # the wire). "20-F" FPI / "40-F" Canadian-MJDS — §16-exempt, files NO Form 4; the insider signal is
    # structurally unavailable, not quiet. Display identity like origin, never a call input (#3/#4). None =
    # not a foreign filer / unknown.
    foreign_filer_form: str | None = None
    # The RESOLVED vendor price symbol (migration 0032) — carried verbatim from the master (``identity_for``).
    # A non-null value is the EXCEPTION: the name is priced under a different symbol than its SEC ticker
    # (EXMPL priced under "EXMPLD"). Display identity like origin, never a call input (#3). ``None`` = priced
    # under the canonical ticker (the common, healthy case) — the FE renders the note ONLY when set, and the
    # watchlist export emits ``price_symbol ?? ticker`` so TradingView resolves the right listing.
    price_symbol: str | None = None
    # WHAT the company DOES — the two-level business type (Business-Type M1), DERIVED ON READ by the master
    # join (``identity_for`` -> ``resolve_business_type`` over the stored ``sector``/name/ticker + the 0033
    # re-tag). MONITOR display identity like origin: never promoted (#11), never a call input (#3/#4).
    # ``business_type`` is the EFFECTIVE leaf (the stored re-tag already folded in); ``None`` = unclassified
    # (un-enriched — the FE renders its own visible group, never a guess).
    business_type: BusinessType | None = None
    # The super-sector rollup of the effective leaf ("are the utilities moving?"); ``None`` iff the leaf is.
    business_supersector: BusinessSupersector | None = None
    # The stored operator re-tag VERBATIM (0033; NULL = classified by the maps — the store-on-diff exception
    # marker). Non-null lets the FE mark "your tag" and offer the revert-to-derived (reversibility, WB #1).
    business_type_override: BusinessType | None = None
    # The royalty/streaming OVERLAY (a company-NAME tell; SIC-invisible class) — co-exists with the leaf,
    # derive-only. Honest loudness: the FE marks ONLY when True (measured live: 32 of 8,106 names).
    royalty: bool = False
    # What the instrument IS (``equity``/``etf``), carried verbatim from the master — an ETF's sleeve label
    # keys on THIS, not the SIC maps (a fund has no sector). ``None`` only for a pre-migration hand-built row.
    instrument_kind: InstrumentKind | None = None
    segment: str | None = None
    purity: ScoredFigureOut
    runway: ScoredFigureOut
    catalysts: ScoredFigureOut
    dilution: ScoredFigureOut
    market_cap: ScoredFigureOut
    fit: str
    # DATA-HEALTH (#1 thin-history flag) — the name's stored EOD bar-dates in the trailing year fall below the
    # longest active price-history lookback (``THIN_HISTORY_BARS`` = 200), so the history-window reads may be
    # STARVED. A derive-on-read bar COUNT (from ``recent_distinct_bar_counts``), NEVER persisted and NEVER a
    # call input — structurally out of the call path (like origin). It COVERS the resolver's blind spots: a
    # genuinely-uncovered name (0 bars, no resolvable symbol) still flags True. Honest loudness: the FE
    # renders the flag ONLY when True (a healthy name shows nothing).
    thin_price_history: bool = False
    # DATA-HEALTH note (0056) — the operator marked this name's price feed with a KNOWN LIMITATION: the vendor
    # serves no history for its symbol (its tape builds one bar per night; it can never be restated or
    # backfilled). The value is the operator's recorded reason; ``None`` = no active mark (the common case —
    # the FE renders the quiet note ONLY when set). Operational state read LIVE (the mark describes the feed,
    # not a fact as-of anything), display-only, never a call input — structurally out of the call path.
    price_feed_limitation: str | None = None

    @classmethod
    def from_scored(
        cls,
        m: ScoredMember,
        ciks: Mapping[UUID, str | None],
        tickers: Mapping[UUID, str | None],
        identity: Mapping[UUID, Mapping[str, str | bool | None]] | None = None,
        thin_history: Mapping[UUID, bool] | None = None,
        limitations: Mapping[UUID, str] | None = None,
    ) -> "ScoredMemberOut":
        cik = ciks.get(m.security_id)
        ident = (identity or {}).get(m.security_id, {})

        def fig(f: ScoredFigure) -> ScoredFigureOut:
            return ScoredFigureOut(
                pips=f.pips,
                value=f.value,
                provenance=[_provenance_out(p, cik) for p in f.provenance],
            )

        def s(key: str) -> str | None:
            v = ident.get(key)
            return v if isinstance(v, str) else None

        return cls(
            security_id=m.security_id,
            ticker=tickers.get(m.security_id),
            name=s("name"),
            sector=s("sector"),
            exchange=s("exchange"),
            category=s("category"),
            origin=s("origin"),
            foreign_filer_form=s("foreign_filer_form"),
            price_symbol=s("price_symbol"),
            business_type=s("business_type"),
            business_supersector=s("business_supersector"),
            business_type_override=s("business_type_override"),
            royalty=bool(ident.get("royalty", False)),
            instrument_kind=s("instrument_kind"),
            segment=m.segment,
            purity=fig(m.purity),
            runway=fig(m.runway),
            catalysts=fig(m.catalysts),
            dilution=fig(m.dilution),
            market_cap=fig(m.market_cap),
            fit=m.fit,
            thin_price_history=bool((thin_history or {}).get(m.security_id, False)),
            price_feed_limitation=(limitations or {}).get(m.security_id),
        )


class WorkbenchScored(BaseModel):
    """The Workbench scored read for a thesis: its value-chain segments + the scored members (the UI groups
    by `member.segment`). Re-derived on read — never persisted."""

    thesis_id: UUID
    asof: date
    segments: list[Segment] = []
    members: list[ScoredMemberOut] = []


class PriceIngestOut(BaseModel):
    """The per-security price pull's receipt (the finalize screen's decoupled price leg): how many EOD
    bars appended (0 = already current — the ingest is incremental), how many overlap bars were
    RE-VERSIONED (a source restatement, e.g. a split re-base — the exceptional path; source-strategy
    Option A), and the latest bar now on file.
    """

    security_id: UUID
    ticker: str
    bars_reversioned: int = 0
    bars_appended: int
    latest_bar: date | None = None  # None = the source returned nothing (e.g. an unquoted line)


class SetBusinessTypeRequest(BaseModel):
    """Body for ``POST /workbench/securities/{security_id}/business-type`` — the operator's per-security
    business-type RE-TAG (Business-Type M1). ``business_type`` is the leaf to tag, or ``null`` to CLEAR the
    re-tag (the visible revert back to the maps-derived classification — reversibility, WB #1). Identity
    metadata, never a fact (#3); the server stores it ONLY when it differs from the derived leaf (0033
    store-on-diff) and stamps ``operator:retag`` as the basis."""

    business_type: BusinessType | None = None


class BusinessTypeOut(BaseModel):
    """The re-tag receipt: the security's business-type read AFTER the write, re-derived server-side —
    what every scored surface will now show (#6: the response shows the effective state, not an echo).
    """

    security_id: UUID
    # the EFFECTIVE leaf after the write (re-tag folded in); None = unclassified (no sector, no tag)
    business_type: BusinessType | None = None
    business_supersector: BusinessSupersector | None = None
    # the STORED re-tag after store-on-diff coercion: None = classified by the maps (an agreeing pick
    # coerces to None — the derived read already says it), non-null = the standing exception
    business_type_override: BusinessType | None = None
    royalty: bool = False


class SecurityMatchOut(BaseModel):
    """A security-master match for the Workbench's add-a-name typeahead (Slice 4b) AND the surface-ETF
    resolve receipt (ETF Sleeve, Slice 1). The operator picks the exact row; its ``security_id`` is then
    placed into the basket. A discovery net over the EXISTING per-tenant master (INVARIANT #11) — every match
    is a real member, nothing is ingested or guessed.

    ``instrument_kind`` is what the row IS — ``equity`` (the typeahead default) or ``etf`` (returned by the
    surface-ETF resolve so the FE adds it as a ``fund`` sleeve). Identity, never a call input (#4/#6).
    """

    security_id: UUID
    ticker: str
    name: str | None = None
    cik: str | None = None
    instrument_kind: InstrumentKind = InstrumentKind.EQUITY


class ResolveEtfRequest(BaseModel):
    """Body for ``POST /workbench/securities/resolve-etf`` (ETF Sleeve, Slice 1; steward only) — the ETF ticker
    to surface as a ``fund`` sleeve. Just the ticker: the server resolves it (lookup-or-create) and marks it
    ``instrument_kind='etf'`` — operator-DECLARED, never auto-detected (#3, no LLM). The ticker is stripped,
    uppercased and must be 1 to 12 letters, digits, dots or hyphens, starting with a letter or digit (else 422).
    """

    ticker: TickerIn


class EtfHoldingOut(BaseModel):
    """One holding on the wire (ETF Sleeve, Slice 2a). ``ticker`` is the holding's best-known ticker —
    the filing's own where it carried one, else (for a held/available match) its CUSIP resolved to a US
    ticker via OpenFIGI; ``None`` only when nothing matched (``unresolved``). ``cusip``/``isin`` are the
    FILING's own identifiers, carried alongside as provenance (coverage varies by filing agent — some
    stamp no ticker at all). Plus the weight and — for the held/available buckets — the matched master
    ``security_id``.
    """

    name: str | None = None
    ticker: str | None = None
    cusip: str | None = None
    isin: str | None = None
    pct_val: float | None = None
    val_usd: float | None = None
    security_id: UUID | None = None


class EtfHoldingsOut(BaseModel):
    """A ``fund`` sleeve's N-PORT holdings + basket overlap (ETF Sleeve, Slice 2a) — RESPONSE-ONLY
    discovery context, recomputed per click, never persisted (the operator's promote stays the only
    spine writer, #11).

    ``report_date`` is the holdings VINTAGE (N-PORT is quarter-end, ~60 days lagged — fine for a
    discovery seed); ``source_ref`` the EDGAR filing index URL the whole answer traces to (#6). The
    three buckets partition ALL ``holdings_count`` positions — ``held`` (in this thesis's basket) ·
    ``available`` (in the master, not the basket) · ``unresolved`` (no master match — SHOWN, never
    dropped, #9). Weight-sorted, heaviest first.

    The fund INTERNALS ride the SAME N-PORT (no extra fetch): ``net_assets`` = AUM (the fund's size),
    with the ``total_assets``/``total_liabs`` composition it nets down from (net = gross − liabilities).
    Display-only context on the sleeve dossier — never a signal (#4/#6); ``None`` if a filer omits them.
    """

    report_date: date | None = None
    source_ref: HttpUrlOut  # the N-PORT filing link; None when it is not a safe http(s) URL
    holdings_count: int
    net_assets: float | None = None
    total_assets: float | None = None
    total_liabs: float | None = None
    held: list[EtfHoldingOut] = []
    available: list[EtfHoldingOut] = []
    unresolved: list[EtfHoldingOut] = []


class SegmentIn(Segment):
    """A value-chain link as a REQUEST sends it: ``Segment`` with the request limits (a 200-character label, a
    2,000-character descriptor). Stored links are read as ``Segment``, which carries none (security hardening PR 3).
    """

    label: Line
    descriptor: Prose | None = None

    def to_domain(self) -> Segment:
        return Segment.model_validate(self.model_dump())


class BasketMemberIn(BasketMember):
    """A basket row as a REQUEST sends it: ``BasketMember`` with the request limits (one-line fields 200 characters,
    ``thesis_fit`` 2,000, at most 200 surfaced terms of 200 characters each). ``ticker`` is a one-line label here,
    not the strict ticker pattern: a name with no ticker is sent under its company name. Stored rows are read as
    ``BasketMember``, which carries none (security hardening PR 3).
    """

    ticker: Line
    role: Line
    detail: Line | None = None
    segment: Line | None = None
    thesis_fit: Prose | None = None
    surfaced_terms: list[Term] = Field(default_factory=list, max_length=SURFACED_TERMS_MAX)

    def to_domain(self) -> BasketMember:
        return BasketMember.model_validate(self.model_dump())


class PromoteThesisRequest(BaseModel):
    """The promote/update payload — a thesis-with-chain. The router builds a domain Thesis (the
    segment-consistency validator runs) under the CURRENT tenant (the resolver, not the body), then upserts
    it (create when `id` is null, update otherwise). Scores are NOT sent — they re-derive on read.
    `authored_by` is honored from the body for the two live member values (`system_drafted` = the
    description is a model draft / `operator_edited` = the operator changed it); the RETIRED
    `operator_set` is legacy-translated to `signed_off=true` + `system_drafted`, never stored
    (Discovery cleanup S1). `signed_off` (the per-name endorsement) round-trips as a marker — it never
    gates promotion.
    """

    id: UUID | None = None
    name: Line
    narrative: Narrative
    ticker: Line | None = None
    basket: list[BasketMemberIn] = Field(default=[], max_length=BASKET_MAX)
    segments: list[SegmentIn] = Field(default=[], max_length=SEGMENTS_MAX)
    # The identity-coherence override (fail-closed with an escape hatch — the gate idiom): promote REJECTS
    # (422) a member whose shown ticker disagrees with its bound master row (cross-company / label-drift,
    # the misbind class) UNLESS that member's security_id is listed here — an explicit, per-member, LOGGED
    # acceptance ("I know the label and the binding disagree; bind it anyway"). Never blanket, never
    # remembered across promotes.
    identity_overrides: list[UUID] = Field(default=[], max_length=IDENTITY_OVERRIDES_MAX)


class PromoteIngestRef(BaseModel):
    """The promote response's ingest kick (PR-4): a promote that ADDED members starts their back-half
    ingest (Form 4 + 8-K + 13D/G + EOD — the same per-thesis unit the cron runs, scoped to the new ids)
    as a background job so a fresh basket needn't wait for the nightly cron. ``new_members`` is THIS
    promote's newly-added count; the FE polls ``GET .../ingest/jobs/{job_id}``. Absent (``ingest`` null)
    = nothing was added, nothing was kicked (the cost thread: every editor Save promotes, so only
    genuinely-new names ever pay)."""

    job_id: str
    new_members: int


class PromoteOnboardingRef(BaseModel):
    """X1 — the promote added COLD names (no other live basket holds them) that were QUEUED for the staged
    onboarding job instead of ingested at once: more of them than the fast lane takes
    (``Settings.onboard_fast_lane_max``), or the promote landed inside the nightly window. ``queued`` = this
    promote's cold names now waiting (including any already queued), ``new_members`` = its newly-added count,
    ``reason`` = why they were queued. The FE polls ``GET .../onboarding`` for their progress."""

    queued: int
    new_members: int
    reason: str


class PromoteOut(ThesisDetail):
    """The promote response: the saved ``ThesisDetail`` (the FE re-snapshot — unchanged) + the ADDITIVE
    ``ingest`` ref when this promote kicked a new-member ingest job (the fast lane), or the ADDITIVE
    ``onboarding`` ref when its cold names were queued for the staged onboarding job (X1). At most one of the
    two is set. Optional/defaulted, so every pre-existing consumer of the promote response keeps its exact
    shape."""

    ingest: PromoteIngestRef | None = None
    onboarding: PromoteOnboardingRef | None = None


class OnboardingNameOut(BaseModel):
    """X1 — one name in the staged onboarding queue (``security_onboarding``). ``legs_done`` is its checkpoint;
    ``parked`` = waiting (queued or in progress) and ``in_live_basket`` false: no live basket holds it any more,
    so the job leaves it — re-adding the name resumes it (the readout's ``counts.parked`` counts these rows; a
    failed or done name is never parked). ``last_error`` is the latest leg failure (on a ``done`` row: a tail
    leg's note).
    """

    security_id: UUID
    ticker: str | None = None
    name: str | None = None
    status: Literal["queued", "in_progress", "done", "failed"]
    legs_done: list[str]
    attempts: int
    last_error: str | None = None
    source: str
    in_live_basket: bool
    parked: bool
    enqueued_at: datetime
    last_attempt_at: datetime | None = None
    finished_at: datetime | None = None


class OnboardingRunOut(BaseModel):
    """X1 — the latest run of the onboarding job (its artifact, ``data/onboard_runs``): ``stopped`` = why it
    ended (``done`` / ``window`` / ``pass_running`` / ``budget_names`` / ``budget_time`` / ``daily_cap``),
    ``counts`` = names per outcome (``done`` / ``requeued`` / ``failed`` / ``yielded`` / ``busy`` / ...).
    """

    started_at: datetime
    finished_at: datetime | None = None
    status: str
    run_kind: str | None = None
    stopped: str | None = None
    detail: str | None = None
    counts: dict[str, int] = Field(default_factory=dict)


class OnboardingReadoutOut(BaseModel):
    """X1 — the staged onboarding queue as the operator reads it (``pipeline/onboarding.readout``): ``counts``
    per status (+ ``parked``), the PENDING names (failed first), the latest done ones, the latest run, the
    nightly window the job yields to, and ``stalled`` (names waiting with no finished run for
    ``Settings.onboard_stalled_after_h`` — LOUD). Quiet unless a name failed or the queue stalled (WB#3).
    """

    counts: dict[str, int]
    pending: list[OnboardingNameOut]
    recent_done: list[OnboardingNameOut]
    last_run: OnboardingRunOut | None = None
    window: str
    stalled: str | None = None
    # quiet: the daily cap (``Settings.onboard_daily_max_names``) is reached and loading resumes after
    # midnight — the job is idle on purpose, so a capped queue never reads as STALLED
    paused: str | None = None
    history_legs: list[str]


class IngestJobResultOut(BaseModel):
    """A done ingest job's summary — what landed, per fact kind (append counts from the run's
    ``NameResult``s; re-versioned rows are folded in, matching the CLI's tallies). Counts only, never a
    signal or a score."""

    members: int  # names walked (had a resolved id in the scope)
    form4: int = 0
    price_bars: int = 0
    form8k: int = 0
    sched13: int = 0
    fund_shares: int = 0


class IngestJobStatusOut(BaseModel):
    """The ingest-job poll body. ``queued`` = waiting behind this thesis's running ingest (one follow-up
    run, never a parallel one); ``done`` carries the ``result`` summary; ``failed`` carries an
    operator-facing ``error`` (the per-name partial-failure summary, a timeout, or an unexpected fault —
    VISIBLE, never silent; the nightly cron remains the backstop either way)."""

    job_id: str
    status: Literal["queued", "running", "done", "failed"]
    result: IngestJobResultOut | None = None
    error: str | None = None


class ProduceTermsRequest(BaseModel):
    """Body for ``POST /theses/{id}/terms`` (optional). ``seeds`` are the operator-anchored canonical compounds
    (e.g. the known psychedelic compounds) — persisted as operator-authored SIGNAL, the recall guarantor against
    keyword-gen non-determinism. Omitted / empty seeds -> regenerate preserves the thesis's EXISTING operator
    seeds and just re-rolls the LLM-proposed terms."""

    seeds: list[Term] = Field(default=[], max_length=SEEDS_MAX)


class TermEdit(BaseModel):
    """One operator-edited term in the manual save (``PUT .../terms/edit``). The operator owns ``term`` +
    ``tier``; ``authored_by`` is NOT in the body — the server stamps it by diffing against the stored set (a
    naive client must not be able to mark a term ``operator_edited`` and freeze it against regenerate).
    """

    term: Term
    tier: TermTier


class EditTermsRequest(BaseModel):
    """Body for ``PUT /theses/{id}/terms/edit`` — the operator's full, edited term set, saved DIRECTLY (no LLM,
    mirroring LLM-out-of-promote). Authorship is re-stamped server-side: an untouched ``system_drafted`` BROAD
    term keeps its authorship so a later regenerate can re-roll it; only operator-touched entries become
    ``operator_set`` (added) / ``operator_edited`` (re-tiered). An empty list clears the set (a visible operator
    choice)."""

    terms: list[TermEdit] = Field(default=[], max_length=TERMS_MAX)


class TierRecommendation(BaseModel):
    """An advisory tier recommendation for ONE term (INVARIANT #10 — the LLM recommends, the operator decides).
    DISPLAY-ONLY: it is the response of ``POST .../recommend-tiers``, never persisted, never mutating
    ``authored_by``. The operator confirms it via the EXISTING tier toggle (``PUT .../terms/edit``), where
    ``stamp_edited_term_set`` stamps ``operator_edited``. Deliberately a SEPARATE wire type — it never rides on
    ``ThesisDetail.term_set``, so a produce/edit round-trip can't persist it (the ``matched_terms`` precedent).
    Carries NO number (#3): a tier label + a one-line reason."""

    term: str
    recommended_tier: TermTier
    reason: str


# --- Ratify (hybrid-2a) — the first fact-WRITE: confirm an extracted candidate -> the existing ingest_* ---


class _RatifyBase(BaseModel):
    """Common provenance for a ratified scoring fact. ``source`` is the CANDIDATE's BASIS (e.g.
    ``10-k-segment`` vs ``10-k-business-description``) — preserved, NOT flattened to "ratified", so the
    DD-rail basis-provenance stays honest (it's read into the provenance chip, not the score). ``event_date``
    -> the fact's ``valid_from`` (no lookahead). ``ratified_by`` is stamped "operator" server-side.
    """

    security_id: UUID
    source: Line
    source_ref: UrlText
    event_date: RequestDate
    note: Prose | None = None
    # The system estimate the operator was shown (the fact-type's primary value: mix_pct / shares /
    # quarterly_burn). The server compares the ratified value to it -> stamps `vouched` confirmed/overridden
    # PROVENANCE. None = a manual ratify with no estimate shown (vouched stays NULL). Never a scoring input.
    estimate: Money | None = None


class RatifyRevenueMix(_RatifyBase):
    fact_type: Literal["revenue_mix"]
    segment_label: Line
    mix_pct: MixPct


class RatifyShares(_RatifyBase):
    fact_type: Literal["shares_outstanding"]
    shares: Shares
    # ADS-ratio derivation metadata, carried through from the annual-cover candidate (spec §10) —
    # None/None for every 10-Q name and any hand-authored fact (the scorer then computes at 1:1).
    # "known" divides the ordinary count by the ratio (a fraction allowed, W4); "unread" SUPPRESSES the cap (never a
    # 1:1 guess); "terminated" (the ADR program ended on ``ads_ratio_changes_on``) prices 1:1 from that day.
    ads_ratio: AdsRatio | None = None
    ads_ratio_status: Literal["known", "unread", "terminated"] | None = None
    ads_ratio_changes_on: RequestDate | None = None
    # 0229 (``domain.ads``): the filing date of the filing that stated the ratio, and the day whose share basis the
    # count is stated on, carried through from the candidate
    ads_ratio_read_on: RequestDate | None = None
    count_basis_date: RequestDate | None = None


class RatifyCashBurn(_RatifyBase):
    fact_type: Literal["cash_burn"]
    cash_usd: Money
    quarterly_burn_usd: Money
    # the statement's ISO currency (the extractor's ``statement_currency``) and the short-term-investment part
    # inside ``cash_usd`` (0208); omitted = not recorded (never assumed "USD" or 0). The steward checks the part
    # is not above the cash (422).
    currency: CurrencyCode | None = None
    investments_usd: MoneyPart | None = None
    # the burn's year-to-date pace scaled to a quarter (burn sign) and its span, as the candidate carried them (0209);
    # both or neither (else 422), omitted = not recorded: a confirm that does not send them stores none
    ytd_quarterly_burn_usd: Money | None = None
    ytd_burn_days: BurnDays | None = None


class RatifyCatalyst(_RatifyBase):
    """A hand-authored catalyst-CONVICTION fact (the Key-1 arming path — ``fact_catalyst`` via
    ``ingest_catalyst``, ``source='ratified'``). Unlike the extractor-fed types there is no candidate:
    the operator authors the event and MUST cite it (``source_ref`` — the press release / 8-K / IR
    page; provenance is the point, #6). ``event_date`` = when the catalyst became known (valid time,
    no lookahead); ``horizon_end`` optionally pins its relevance horizon (else the liveness default).
    Distinct from the thesis-level catalyst SURFACE (display objects, ``PUT /theses/{id}/catalysts``).
    """

    fact_type: Literal["catalyst"]
    catalyst_type: CatalystType
    grade: Grade
    label: Line
    horizon_end: RequestDate | None = None


# the discriminated body — Pydantic validates the per-type required fields for free (a missing field -> 422)
RatifyFactRequest = Annotated[
    RatifyRevenueMix | RatifyShares | RatifyCashBurn | RatifyCatalyst,
    Field(discriminator="fact_type"),
]


class RatifiedFactOut(BaseModel):
    fact_id: UUID
    fact_type: str


# --- FLAG-explanation drafter (M4b — the LLM seam) — a DISPLAY aid, NOT a fact ---


class LocatedPassageIn(LocatedPassage):
    """A located passage as the explain REQUEST sends it back: ``LocatedPassage`` with the request limits (an excerpt
    of at most 4,000 characters; one-line fields 200; ``source_ref`` 2,000). The extract RESPONSE builds
    ``LocatedPassage`` from SEC text and carries none (security hardening PR 3)."""

    kind: Line
    source_ref: UrlText
    anchor: Line
    excerpt: Excerpt


class ExtractedFactIn(ExtractedFact):
    """The body of ``POST /workbench/facts/explain``: the candidate the extract endpoint returned, sent back as is,
    held to the request limits (at most 10 passages, at most 20 flags, the text classes of
    ``domain/text_types.py``, finite numbers). The extract RESPONSE is ``ExtractedFact``, which carries none: a
    server-built value is never refused on its way out (security hardening PR 3)."""

    fact_type: Line
    source: Line
    source_ref: UrlText
    event_date: RequestDate
    note: Prose = ""
    value: FiniteFloat | None = None
    cash_usd: FiniteFloat | None = None
    quarterly_burn_usd: FiniteFloat | None = None
    statement_currency: Line | None = None
    investments_usd: FiniteFloat | None = None
    flags: list[Line] = Field(default_factory=list, max_length=EXPLAIN_FLAGS_MAX)
    located_passages: list[LocatedPassageIn] = Field(
        default_factory=list, max_length=EXPLAIN_PASSAGES_MAX
    )
    estimate_source: Line | None = None
    ads_ratio: AdsRatio | None = None
    ads_ratio_status: Line | None = None
    ads_shares_per_ads: AdsRatio | None = None
    ads_ratio_changes_on: RequestDate | None = None
    ads_ratio_read_on: RequestDate | None = None
    count_basis_date: RequestDate | None = None
    # the burn pace (V2 extractor correctness PR 3), sent back as the extract returned it; display only
    ytd_quarterly_burn_usd: FiniteFloat | None = None
    pace_caveat: Prose | None = None


class FlagExplanationOut(BaseModel):
    """The model-drafted, plain-English explanation of a FLAG candidate, shown ALONGSIDE the raw passage.

    Deliberately carries NO value field: it is display-only and never rides the ratify rail (the ratified
    number comes solely from the operator's typed field on ``RatifyFactRequest``). ``grounded=False`` (with an
    empty ``explanation``) is the honest no-explanation / fail-open signal — the UI shows the raw passage and
    manual ratify exactly as today. (INVARIANT #3.)"""

    explanation: str
    grounded: bool


# --- S5: the narrative→chain DECOMPOSE drafter (the SECOND LLM seam) — a DISPLAY draft, never a fact ---


class DraftCoverageOut(BaseModel):
    """How much of the universe the draft's EFTS enumeration actually covered (the #9 rule-2/3 instrument on
    the wire): a sub-threshold gap used to pass looking complete (logged only); now the pages fetched vs
    attempted — and the TERMS whose pages are still missing — ride every draft to the operator. RUN state,
    display-only, never persisted."""

    pages_ok: int
    pages_attempted: int
    failed_terms: list[str] = []


class DraftReportOut(BaseModel):
    """The draft run's honesty report — every formerly-silent recall-loss mode, named per run (#9 rules 2/3):
    EFTS coverage, the hit-capped terms (enumeration truncated at the cap — deep hits not searched), the
    tail-sweep outcome (``ran`` / ``truncated`` / ``failed`` / ``busy`` / ``skipped`` — a lost or cut-off sweep is
    no longer indistinguishable from "no foreign names exist"), the narration fill (M of N placed/verify names
    carrying thesis-fit prose), and whether the organize call was cut off.
    Value-free (#3) and RESPONSE-ONLY — display run state, never a fact, never persisted; the Workbench strip
    renders it quiet at 100% healthy, loud on any gap (inverse loudness)."""

    coverage: DraftCoverageOut
    capped_terms: list[str] = []
    # terms that returned zero EDGAR hits — a seed here placed no names (compute-on-read, response-only)
    empty_terms: list[str] = []
    # "truncated" = cut off at the token limit (the text that arrived is used; names may be missing); "busy" =
    # another discovery for the card was sweeping at that moment; both loud, like "failed"
    tail_sweep: Literal["ran", "truncated", "failed", "busy", "skipped"]
    narration_needed: int
    narration_filled: int
    # which SCOPE this run used: "seeds_only" = SIGNAL-seeds-only discovery + no tail-sweep (the fast
    # lane). DEFAULTED so a previously-saved run-of-record artifact (written before scope existed) still
    # validates through the run loader as "full" — a required field would 422 every historical run.
    scope: Literal["full", "seeds_only"] = "full"
    # the organize call was CUT OFF at the token limit: its partial layout is kept and every name it missed is in
    # "Discovered" (the reconciler owns completeness), but the layout is incomplete. Defaulted for old runs.
    organize_truncated: bool = False


class ChainDraftOut(BaseModel):
    """The narrative→chain draft (Slice 5b): the value-chain SEGMENTS the model proposed + each proposed name
    resolved against the master to PLACED / AMBIGUOUS / ABSENT (exact membership decides — INVARIANT #11).

    RESPONSE-ONLY and value-free: it carries NO score/number field, and the endpoint persists NOTHING — a
    placed name is UNSCORED until the operator extract→ratifies it, and the operator's promote is the only
    writer. ``segments`` / ``placements`` reuse the resolver's domain result types directly (the wire is the
    resolver's output). ``report`` is the run's honesty report (coverage / capped terms / tail-sweep /
    narration — ``DraftReportOut``): ALWAYS set by ``execute_draft``, optional on the wire only so a reader
    handles its absence."""

    thesis_id: UUID
    segments: list[ResolvedSegment] = []
    placements: list[ResolvedPlacement] = []
    report: DraftReportOut | None = None


# --- Async draft delivery (kick-off → poll): the draft is a JOB, not a held-open request ---


class DraftChainIn(BaseModel):
    """The OPTIONAL draft kick-off body — the draft SCOPE. ``full`` (the default; an ABSENT body or field
    means full, so today's no-body FE kick-off is untouched) runs the whole pipeline; ``seeds_only`` is the
    fast lane: discovery enumerates ONLY the term set's SIGNAL seeds — the operator's own ratified anchors —
    and the Opus tail-sweep is skipped outright (never invoked). Scope narrows the INPUT the operator chose,
    never the results (#9 stays whole: nothing found is dropped, and the report names which scope ran).
    """

    scope: Literal["full", "seeds_only"] = "full"


class DraftJobRef(BaseModel):
    """The 202 kick-off body — the draft started as a background JOB (it takes minutes; held open it 504'd at the
    proxy). The FE polls ``GET .../draft-chain/jobs/{job_id}`` for the result. Only the DELIVERY changed; the
    draft logic is unchanged."""

    job_id: str
    status: Literal["running", "done", "failed"]


class DraftJobStatus(BaseModel):
    """The poll body. ``done`` carries the ``result`` (the ChainDraftOut); ``failed`` carries an operator-facing
    ``error`` (discovery-not-ready, a timeout, or an unexpected fault — VISIBLE, never a silent empty draft, #9).
    A benign fail-open (no key / the model declined) is ``done`` with an EMPTY draft, not a failure.
    """

    job_id: str
    status: Literal["running", "done", "failed"]
    result: ChainDraftOut | None = None
    error: str | None = None


# --- Run loader (the saved-draft-run picker) — RUN metadata, never a fact ---


class SavedRunSummary(BaseModel):
    """One saved draft-run artifact's summary for the run-loader picker (the cheap label fields — never the
    draft itself; the detail endpoint returns the inner ``ChainDraftOut``). RUN metadata only: no score, no
    number (#3). ``run_id`` is the artifact's filename stem (the detail-endpoint path segment)."""

    run_id: str
    written_at: str | None = None
    job_id: str | None = None
    placement_count: int
    segment_count: int


# --- Triage session (the resumable prune) — one MUTABLE opaque blob per thesis, NOT the spine ---


class TriageSessionPut(BaseModel):
    """The autosave body: the FE's ENTIRE editor working state serialized to one opaque JSON blob. ``state`` is
    ``dict`` — the backend NEVER interprets it (the FE owns and shapes it); ``schema_version`` is the FE's, so a
    future breaking shape change is decidable on restore. A session is NOT a fact: this write persists zero spine
    rows (``test_session_put_writes_no_spine_rows``)."""

    schema_version: int
    # opaque: nesting at most ``STATE_MAX_DEPTH`` here; the serialized size is bounded by the route on the raw body
    state: OpaqueState


class TriageSessionEnvelope(BaseModel):
    """A stored session: the opaque ``state`` plus the thin envelope the store types (thesis + version +
    server-stamped ``updated_at``). Returned by PUT and nested in GET when a session exists."""

    thesis_id: UUID
    schema_version: int
    updated_at: str
    state: dict[str, Any]


class TriageSessionGet(BaseModel):
    """The restore body. ``session`` is the envelope when one exists, or ``null`` for GENUINELY-ABSENT (no prune
    saved yet → the FE seeds fresh). A load FAILURE is a non-2xx, never ``session: null`` — so the FE never
    mistakes a transient error for "no session" and silently discards a real prune."""

    session: TriageSessionEnvelope | None = None


# --- Thesis-list authoring: the catalyst SURFACE + kill criteria (spine children, operator-owned) ---


class CatalystIn(BaseModel):
    """One catalyst-surface entry (a narrative binary event the card's surface renders between entry
    and exit-by) — display objects, distinct from the conviction FACTS (``RatifyCatalyst``). The list is
    replaced whole (the operator edits it as a list). ``id`` (V2 W6b): send back the id each row was read with so
    it keeps its identity (a counting entry is keyed by it); a row without one is a new row, and an id that is not
    on this card is never adopted (the row gets a fresh one)."""

    id: UUID | None = None
    label: CatalystLabel
    kind: Line | None = None  # display kind e.g. "earnings", "regulatory"
    when_date: CatalystDate | None = (
        None  # dated -> enters the catalyst_surface filter; None = fuzzy
    )
    when_label: Line | None = None  # display string e.g. "~3wk", "Q3"


class KillCriterionIn(BaseModel):
    """One kill criterion — the operator's documented "what would kill this thesis"; feeds the
    deterministic counter-case (the card stops reading "no documented counter-case")."""

    text: Prose


class ExclusionIn(BaseModel):
    """One durably-excluded name (#7): the operator's NO with the optional why. Full-list replaced
    via the sole writer; discovery never filters on it (#9) — the editor grays, visibly."""

    security_id: UUID
    ticker: Line | None = None
    reason: Prose | None = None


# The full-list bodies of ``PUT /theses/{id}/catalysts`` / ``kill-criteria`` / ``exclusions``, with their item limits.
CatalystList = Annotated[list[CatalystIn], Field(max_length=CATALYSTS_MAX)]
KillCriterionList = Annotated[list[KillCriterionIn], Field(max_length=KILL_CRITERIA_MAX)]
ExclusionList = Annotated[list[ExclusionIn], Field(max_length=EXCLUSIONS_MAX)]


class CatalystCountingIn(BaseModel):
    """Make one calendar row count toward the call, edit what it says, or stop it counting (V2 W6b, the signed
    rule R2). ``counts`` true needs a ``grade`` and a ``citation`` (an http(s) link or an SEC accession number);
    ``security_ids`` names companies on this card (empty = the whole card, Flip only); ``relevant_until`` is
    optional (empty = the 365-day default). ``counts`` false stops it counting; the other fields are then ignored.

    There is deliberately NO time field: the entry counts from the night it is saved, set by the database (R5).
    Unknown keys are refused (422), so a body that carries ``entered_at``, ``recorded_at``, ``valid_from`` or
    ``when_date`` writes nothing. The label is the calendar row's own, never taken from here."""

    model_config = ConfigDict(extra="forbid")

    counts: bool
    grade: Literal["core", "flip"] | None = None
    security_ids: Annotated[list[UUID], Field(max_length=BASKET_MAX)] = []
    citation: UrlText | None = None
    relevant_until: RequestDate | None = None


class MetaIndexIn(BaseModel):
    """The meta index card switch: ``true`` = none of the card's names count toward the call (it stays
    Incubating); ``false`` = a normal card again. Its links and its ingest stay whole either way."""

    meta_index: bool


# --- Decision capture (the operator-decisions log) — an EVENT log, never a scoring fact ---


class DecisionIn(BaseModel):
    """One operator decision to APPEND (gate-1 ratified 2026-07-10). Advisory only (#5): this LOGS a
    fill/pass the operator made elsewhere — nothing routes, nothing blocks. ``take`` opens the thesis's
    (single, v1) position; ``close`` closes it; ``pass`` records a no-act (any state, reason optional);
    ``void`` points ``voids`` at a mistaken row — the reversibility inverse, never a delete."""

    action: Literal["take", "pass", "close", "void"]
    decision_date: RequestDate  # VALID time — the day the fill/decision happened (the route: never after today)
    security_id: UUID | None = None  # the name acted on (defaults to thesis-level for a pass)
    shares: DecisionAmount | None = None
    price: DecisionAmount | None = None
    reason: Prose | None = None
    voids: UUID | None = None  # required iff action == "void"


class DecisionOut(BaseModel):
    """One logged decision. ``call_state``/``call_verdict`` are the platform's stance when it was
    logged (display denormalization — attribution re-derives from the calls-log join); ``voided``
    marks a row a later ``void`` points at (the strip grays it — visible, never hidden)."""

    id: UUID
    action: Literal["take", "pass", "close", "void"]
    decision_date: date
    security_id: UUID | None = None
    shares: float | None = None
    price: float | None = None
    reason: str | None = None
    voids: UUID | None = None
    call_state: str | None = None
    call_verdict: str | None = None
    recorded_at: str
    voided: bool = False


# ---------- The Scoreboard (SCORE) — the forward record, served ----------


class TransitionOut(BaseModel):
    """One intra-run change in the record's read of the member (Slice C3) — the drawer's
    un-numbered "record trail" (deliberately NOT a chip: the numbered ledger stays
    chip-events-only). ``field`` ∈ {verdict, entry_grade, conviction_grade} — never the daily
    confidence wobble; values are the wire tokens, None = unset. ``asof`` = the card that FIRST
    said the new value (a gap lands the change on the later card — a recorded fact)."""

    asof: date
    field: str
    from_value: str | None = None
    to_value: str | None = None


class ScoreboardEpisodeOut(BaseModel):
    """One arm episode from the record, scored — a ledger row. Outcome fields keep replay's
    canonical names (``forward_return`` = arm→exit_by on realized closes ≤ the request asof).
    ``status``/``matured``/``censored_start`` are the record-honesty flags: open = a RUNNING
    return, not a verdict; metrics judge only matured + non-censored episodes.

    The excursion pair reports how far the episode ran each way before its exit, on two bases:
    ``peak_*``/``trough_*`` are CLOSE-based (maximum favorable / adverse excursion, MFE / MAE — the
    same basis as ``forward_return``), and ``intraday_high_*``/``intraday_low_*`` are the WICK
    extremes, null unless every bar in the window carries the column (they never fall back to the
    close). ``path`` is the window's closes, ascending — variable length, one episode's own span, so
    two rows' paths share no time axis; ``dearm_index`` marks the de-arm on it, null when the de-arm
    fell outside the scored window. All descriptive: no metric reads them.

    ``truncated`` = the episode's horizon extends past the end of THIS NAME'S price tape
    (``exit_by > tape_edge(name)``, read within the request as-of). It asks the tape, never the
    calendar: an ``exit_by`` that fell on a weekend or a market holiday sits before a live name's
    tape edge, so nothing was missed and the flag is false. A still-running episode is truncated by
    construction (the as-of caps the tape edge too) and several render sites depend on that to
    phrase a running return honestly.

    ``tape_behind_market`` is the LOUDNESS half — ``truncated`` and the market printed past this
    horizon anyway (``exit_by < tape_edge(market)``, the latest bar anywhere in the tenant's tape
    under the same caps). Strictly narrower: it drops the two cases where falling short is not this
    name's fault — an episode maturing today (no close exists until after the bell) and a globally
    stalled feed (nobody is starved; that is the record-freshness alarm). What is left is a name
    genuinely behind the market, and it is what the ledger badge gates on, together with
    ``matured``. The field states the fact; this states whether the fact is worth shouting."""

    thesis_id: UUID
    security_id: UUID
    ticker: str | None = None
    company_name: str | None = (
        None  # the security's registered master name — shown beside the ticker
    )
    is_headline: bool = False
    theme_armed: bool = False
    arm_date: date
    dearm_date: date | None = None
    close_reason: str
    status: Literal["open", "closed"]
    matured: bool
    censored_start: bool
    # record-provenance (2d) — did the ARM rest on trustworthy ingest? Honesty flags only, composed
    # AFTER scoring (a flagged episode scores identically; it just leaves the aggregate metrics):
    arm_ingest_fresh: bool | None = None  # the arm-date run's R2b stamp, raw (None = legacy)
    freeze_era: bool = False  # armed inside the 2026-07 EDGAR freeze window
    thaw_lag_days: int | None = None  # max ingest lag of the arm's cited form4 facts
    ingest_flagged: bool = False  # the rollup: the INGEST badge + metric exclusion
    ingest_note: str | None = None  # the composed human "why" — None when clean
    # run identity (F1 / migration 0044) — which POLICY and which CODE wrote the arm-date row. Pure
    # provenance: no flag, no badge, no metric exclusion. All None on a legacy row (the stamp predates it)
    # and on a replayed episode (a recompute has no recorded run). The raw fields ride beside the composed
    # note so the full hash is always available (#6 — show the work); the note is the only thing rendered,
    # and it is authored HERE-side so the hash is shortened in exactly one place in the codebase.
    arm_config_hash: str | None = None
    arm_code_sha: str | None = None
    arm_run_kind: str | None = None  # 'cron' | 'manual' | 'backfill'
    run_identity_note: str | None = None
    verdict: Verdict | None = None
    entry_grade: Grade | None = None
    conviction_grade: Grade | None = None
    confidence: float | None = None
    exit_by: date | None = None
    arm_until: date | None = None
    warm_date: date | None = None
    triggers_at_arm: list[TriggerRefOut] = []  # the WHY behind the arm (invariant #6)
    # Slice C — the run's own record detail (each traces to a recorded card, #6; both DEFAULT on
    # the replay path, whose snapshots carry no risk/missing detail — old artifacts parse fine):
    dearm_detail: str | None = None  # composed WHY, ``close_reason == "dearmed_other"`` only
    # the member's fired risks over the run, deduped (kind, event_date) — a stamped date is when
    # the record FIRST carried the risk, not the market event date (see scoreboard/schema.py)
    risk_events: list[TriggerRefOut] = []
    # C3: the member's intra-run verdict/grade changes — the un-numbered record trail
    transitions: list[TransitionOut] = []
    entry_close: float | None = None
    exit_close: float | None = None
    exit_date: date | None = None
    forward_return: float | None = None
    arm_until_return: float | None = None
    warm_return: float | None = None
    peak_return: float | None = None
    peak_date: date | None = None
    # close-based MAE — a real 0.0 when the name never closed below entry, never a missing value
    trough_return: float | None = None
    trough_date: date | None = None
    intraday_high_return: float | None = None  # wick MFE — null unless every bar carries `high`
    intraday_high_date: date | None = None
    intraday_low_return: float | None = None  # wick MAE — null unless every bar carries `low`
    intraday_low_date: date | None = None
    path: list[float] = []  # the scored window's closes, ascending — the ledger sparkline's tape
    dearm_index: int | None = (
        None  # the de-arm's slot in `path`; null when it fell outside the window
    )
    exit_vs_peak_days: int | None = None
    truncated: bool = False  # the horizon extends past the end of this name's (asof-capped) tape
    # ...and the market printed past that horizon anyway — this name is behind, not the feed
    tape_behind_market: bool = False
    insufficient_prices: bool = False  # e.g. a day-1 arm: no bar on/after the arm yet
    operator: "EpisodeOperatorOut | None" = None  # None = no decision logged (the capture gap)
    # Editions S4 — the company's join date in the edition being read. Null on Edition 0 (the record has no
    # join dates: it simply began). On an edition >= 1 the drawer renders ``note`` (set only for an
    # ESTIMATED join); ``armed_on_join_night`` = the arm fell on that estimated night, so the episode is
    # ``censored_start`` there (the true arm date is unknowable).
    edition_join: "EditionJoinOut | None" = None


class EditionJoinOut(BaseModel):
    """The episode's company's join date in an edition (``edition_entry``): the date, whether it is the
    option-A ESTIMATE (a deploy-seed member whose real join predates the snapshot record), the rule that
    produced it, whether the arm fell on that estimated night, and the drawer's backend-authored note.
    """

    entry_date: date
    estimated: bool
    method: str
    armed_on_join_night: bool = False
    note: str | None = None


def _scoreboard_episode_out(
    e: ScoredEpisode,
    ciks: Mapping[UUID, str | None],
    tickers: Mapping[UUID, str | None],
    names: Mapping[UUID, str | None],
) -> ScoreboardEpisodeOut:
    ep, out = e.episode, e.outcome
    return ScoreboardEpisodeOut(
        thesis_id=ep.thesis_id,
        security_id=ep.security_id,
        ticker=tickers.get(ep.security_id),
        company_name=names.get(ep.security_id),
        is_headline=ep.is_headline,
        theme_armed=ep.theme_armed,
        arm_date=ep.arm_date,
        dearm_date=ep.dearm_date,
        close_reason=ep.close_reason,
        status=e.status,
        matured=e.matured,
        censored_start=e.censored_start,
        arm_ingest_fresh=e.arm_ingest_fresh,
        freeze_era=e.freeze_era,
        thaw_lag_days=e.thaw_lag_days,
        ingest_flagged=e.ingest_flagged,
        ingest_note=e.ingest_note,
        arm_config_hash=e.arm_config_hash,
        arm_code_sha=e.arm_code_sha,
        arm_run_kind=e.arm_run_kind,
        run_identity_note=e.run_identity_note,
        verdict=ep.verdict,
        entry_grade=ep.entry_grade,
        conviction_grade=ep.conviction_grade,
        confidence=ep.confidence,
        exit_by=ep.exit_by,
        arm_until=ep.arm_until,
        warm_date=ep.warm_date,
        triggers_at_arm=[_trigger_out(t, ciks, tickers) for t in e.triggers_at_arm],
        dearm_detail=e.dearm_detail,
        # risk triggers carry the EPISODE's security_id by construction (the member filter), so the
        # router's existing sids set already resolves their ticker/CIK — no router change needed
        risk_events=[_trigger_out(t, ciks, tickers) for t in e.risk_events],
        transitions=[
            TransitionOut(asof=t.asof, field=t.field, from_value=t.from_value, to_value=t.to_value)
            for t in e.transitions
        ],
        entry_close=out.entry_close,
        exit_close=out.exit_close,
        exit_date=out.exit_date,
        forward_return=out.forward_return,
        arm_until_return=out.arm_until_return,
        warm_return=out.warm_return,
        peak_return=out.peak_return,
        peak_date=out.peak_date,
        trough_return=out.trough_return,
        trough_date=out.trough_date,
        intraday_high_return=out.intraday_high_return,
        intraday_high_date=out.intraday_high_date,
        intraday_low_return=out.intraday_low_return,
        intraday_low_date=out.intraday_low_date,
        path=list(out.path),
        dearm_index=out.dearm_index,
        exit_vs_peak_days=out.exit_vs_peak_days,
        truncated=out.truncated,
        tape_behind_market=out.tape_behind_market,
        insufficient_prices=out.insufficient_prices,
        operator=_operator_out(e.operator),
        edition_join=(
            EditionJoinOut(**e.edition_join.model_dump()) if e.edition_join is not None else None
        ),
    )


class ScoreboardThesisOut(BaseModel):
    """One thesis's slice of the Scoreboard: record coverage + scored episodes. Present even at
    zero episodes — the record span and an accruing warming window ARE the honest launch state.
    ``record_error`` surfaces an unreadable historical card (fault isolation), never a 500."""

    thesis_id: UUID
    name: str
    ticker: str | None = None
    basket_size: int = 0
    archived: bool = False
    first_call_asof: date | None = None
    last_call_asof: date | None = None
    current_state: str | None = None
    current_verdict: str | None = None
    warming_since: date | None = None
    episodes: list[ScoreboardEpisodeOut] = []
    operator_spans: "list[OperatorSpanOut]" = []  # off-record spans: overrides live here
    decision_anomaly: str | None = None  # a log shape the API should prevent — shown, not fixed
    record_error: str | None = None


def _scoreboard_thesis_out(
    t: ThesisRecord,
    ciks: Mapping[UUID, str | None],
    tickers: Mapping[UUID, str | None],
    names: Mapping[UUID, str | None],
) -> ScoreboardThesisOut:
    return ScoreboardThesisOut(
        thesis_id=t.thesis_id,
        name=t.name,
        ticker=t.ticker,
        basket_size=t.basket_size,
        archived=t.archived,
        first_call_asof=t.first_call_asof,
        last_call_asof=t.last_call_asof,
        current_state=t.current_state,
        current_verdict=t.current_verdict,
        warming_since=t.warming_since,
        episodes=[_scoreboard_episode_out(e, ciks, tickers, names) for e in t.episodes],
        operator_spans=[_operator_span_out(s, tickers) for s in t.operator_spans],
        decision_anomaly=t.decision_anomaly,
        record_error=t.error,
    )


class ScoreboardMetricOut(BaseModel):
    """One claim-tied metric (the replay set, computed over eligible live outcomes). ``claim``
    names which system claim it tests — never a generic hit-rate; below ``n``/``insufficient_n``
    the summary must not be read as a claim (the FE renders it quiet)."""

    name: str
    claim: str
    n: int
    insufficient_n: bool
    summary: dict[str, float | None] = {}
    detail: list[dict[str, Any]] = []
    note: str = ""


class LateNightOut(BaseModel):
    """One late night (L1, operator Q5 = A): a (thesis, as-of) holding a call-of-record recorded at/after
    its night's on-time window closed — the next weekday's 06:00 ET EDGAR open — so it can have read a
    filing SEC accepted after the night. Under the default reading such rows are set aside before the
    per-as-of dedup; under the ``include_late`` reading they are scored. ``recorded_at`` = the first late
    row's stamp, ``edgar_open`` = the window end it missed, ``n_rows`` = late rows on the night,
    ``earlier_recorded_at`` = the stamp of the earlier honest row the late-excluding reading scores instead
    (``null`` = none: the night reads like a cron gap), ``reason`` = the words."""

    thesis_id: UUID
    thesis_name: str
    asof: date
    recorded_at: datetime
    edgar_open: datetime
    n_rows: int = 1
    earlier_recorded_at: datetime | None = None
    reason: str = "recorded after the next EDGAR open"


class ScoreboardSummaryOut(BaseModel):
    """The aggregate strip: counts + the honesty banner + the gated metric set."""

    n_theses: int
    n_with_record: int
    n_episodes: int
    n_open: int
    n_matured: int
    n_censored: int
    n_ingest_flagged: int = 0  # provenance rollup (2d): ledger-visible, out of the aggregates
    n_eligible: int
    n_takes: int = 0  # the operator track: non-voided decisions <= asof
    n_passes: int = 0
    n_overrides: int = 0
    n_voided: int = 0
    record_began: date | None = None
    banner: str
    min_n: int
    metrics: list[ScoreboardMetricOut] = []
    # 2e — the maturity horizon (asof-pure: the countdown is coherent on a scrubbed view too). The
    # projection counts only non-censored, non-flagged future maturities — over currently-recorded
    # episodes, never a promise (new arms or de-arms shift it).
    next_maturity: date | None = None  # min FUTURE exit_by, ledger-wide
    n_maturing_30d: int = 0
    projected_min_n_date: date | None = None  # None = already cleared, or not reachable
    # The nights the record has NOTHING honest for (``pipeline.backfill``; ``calls.reconstructed``):
    # as-ofs <= asof whose EVERY row is a reconstruction, ledger-wide, ascending. The record path
    # scores honest (nightly) rows only — a reconstructed row never opens or closes an episode — so a
    # night that also carries an honest row is scored from it and is NOT listed; the ones here are
    # named once and quietly, never as a per-row chip. Empty = every night has an honest row.
    reconstructed_nights: list[date] = []
    # L1 — the late-night READ POLICY this response was computed under: "excluded" = rows recorded after
    # their night's next EDGAR open were dropped before the per-as-of dedup (an on-time row for the night
    # wins; a late-only night reads like a cron gap); "included" = they were scored, as before L1. Default =
    # the server setting (ALPHADECK_SCOREBOARD_EXCLUDE_LATE); `?include_late=` overrides per request.
    # `late_nights` lists the nights either way. Composes with the reconstructed filter above by AND. "n/a" on an
    # edition >= 1: every page of a re-run is computed the same way, none is late (the list comes back empty,
    # as does `reconstructed_nights`).
    late_policy: Literal["excluded", "included", "n/a"] = "excluded"
    late_nights: list[LateNightOut] = []
    # Record freshness (compute-on-read; the read still writes nothing) — is the call-of-record
    # current NOW, measured against the last EXPECTED Mon-Fri+RUN_AT run (never raw today - edge),
    # exactly like AdminRecordOut. Asof-INDEPENDENT (the record edge + the clock drive it, not the
    # scrubbed view); the FE shows it only on the live view (asof >= today). ``record_edge`` None =
    # the record has never begun — the QUIET state (``days_behind`` None, ``stale`` False).
    record_edge: date | None
    expected_asof: date
    days_behind: int | None
    stale: bool = False
    today: date


class ScoreboardEditionOut(BaseModel):
    """Which EDITION a Scoreboard read shows (editions S4). Edition 0 = the original record: the calls log,
    never stored as an edition (``cut`` null — the record is append-only and current; ``first_night`` /
    ``last_night`` = the calls log's first / latest as-of; no join dates, so the entry counts are null and the
    engine fields too). Edition N >= 1 = a stored re-run of today's rules from each company's join date on
    the public clock, frozen at ``cut`` (the newest row it could hold): ``causes`` names why it was cut
    (``initial`` for Edition 1), ``n_entries_estimated`` of ``n_entries`` join dates are option-A estimates,
    and the engine fingerprint / policy hash / code sha say which rules and code produced it (``code_sha``
    null when unknown, never fabricated)."""

    number: int
    label: str
    causes: list[str] = []
    cut: datetime | None = None
    first_night: date | None = None
    last_night: date | None = None
    n_pages: int | None = None
    n_entries: int | None = None
    n_entries_estimated: int | None = None
    engine_fingerprint: str | None = None
    config_hash: str | None = None
    code_sha: str | None = None
    published_at: datetime | None = None


class EditionCutNoticeOut(BaseModel):
    """The quiet notice for seven days after the AUTOMATIC CUT (editions S7) published the newest edition:
    ``line`` is the backend-authored sentence ("Edition 2 · rule change: … · includes data that arrived since
    Edition 1 · 37 company-nights changed"), ``number`` / ``previous`` the pair the "see what changed" link
    compares, ``unexplained`` true when no declared rule explains the change (the edition is marked).
    """

    number: int
    previous: int
    label: str
    line: str
    published_at: datetime
    n_company_nights_changed: int = 0
    unexplained: bool = False


class ScoreboardEditionsResponse(BaseModel):
    """Every edition the Scoreboard can show, Edition 0 (the original record) first, then each stored
    edition ascending; ``default`` = the edition a ``GET /scoreboard`` with no ``edition`` serves.
    ``notice`` (S7) = the quiet line for seven days after the automatic cut published the newest edition
    (null otherwise)."""

    default: int
    editions: list[ScoreboardEditionOut] = []
    notice: EditionCutNoticeOut | None = None


# --- "what changed" between two editions (editions S6) — the wire twin of ``scoreboard.diff`` -------------


class EditionNightReadOut(BaseModel):
    """One company's read on one night in one edition: ``page`` = the page it comes from (the night itself,
    or that edition's last page before it — the Scoreboard's own carry rule), ``armed``, and — only on an
    armed night — the call's verdict, entry grade, conviction grade and exit-by."""

    page: date
    armed: bool
    verdict: str | None = None
    entry_grade: str | None = None
    conviction_grade: str | None = None
    exit_by: date | None = None


class EditionCompanyNightOut(BaseModel):
    """One changed company-night: ``changed`` = ``["armed"]`` when exactly one edition arms the company, else
    the fields that differ on a night both arm it. ``cause`` (S7) is set only when the later edition was cut
    by the automatic cut from the earlier one: ``rule_change`` / ``unexplained`` (its rules trial proved it,
    with or without a declared rule), ``late_data`` (a night the rules trial re-tested and found unchanged),
    ``data_repair`` (a repair trial: a repair or data that arrived late, not separable), ``not_separated``
    (a night the rules trial did not re-test, or a trial that also carried a deleting repair). Null for any
    other pair of editions — a cause is never guessed."""

    night: date
    before: EditionNightReadOut
    after: EditionNightReadOut
    changed: list[str] = []
    cause: str | None = None


class EditionEpisodeSideOut(BaseModel):
    """One edition's arm episode, scored through the comparison's last night (``forward_return`` = arm ->
    exit-by on realized closes). ``began_mid_arm`` = armed on that edition's first page for the thesis.
    """

    arm_date: date
    last_armed_date: date
    dearm_date: date | None = None
    close_reason: str
    exit_by: date | None = None
    verdict: str | None = None
    entry_grade: str | None = None
    conviction_grade: str | None = None
    began_mid_arm: bool = False
    forward_return: float | None = None


class EditionEpisodeDiffOut(BaseModel):
    """One episode change, paired on (thesis, company, arm date): ``matched`` (same arm date, listed only when
    the run differs — ``differs`` names what), ``moved`` (the same company armed in both over overlapping
    windows, ``arm_shift_days`` apart), ``appeared`` (later edition only), ``vanished`` (earlier edition only).
    ``return_delta`` = later minus earlier score when both are scored. ``armed_before_window`` (appeared /
    vanished) = the run armed before the first compared night and is listed because it runs into the nights
    both editions cover. ``cause``: as on a company-night (null unless the later edition was cut from the
    earlier one)."""

    change: Literal["matched", "moved", "appeared", "vanished"]
    before: EditionEpisodeSideOut | None = None
    after: EditionEpisodeSideOut | None = None
    arm_shift_days: int | None = None
    differs: list[str] = []
    return_delta: float | None = None
    armed_before_window: bool = False
    cause: str | None = None


class EditionNightRunOut(BaseModel):
    """Consecutive compared nights on which one company's change is the same (the same ``changed`` fields
    with the same values of those fields on both sides, and the same ``cause``) — ``nights`` folded so a
    30-night run reads as one line; ``before`` / ``after`` are the reads on its first night."""

    first: date
    last: date
    n_nights: int
    changed: list[str] = []
    before: EditionNightReadOut
    after: EditionNightReadOut
    cause: str | None = None


class EditionCompanyDiffOut(BaseModel):
    """One company that changed: every changed night (``nights``), the same nights folded into runs
    (``runs``), and its episode changes."""

    security_id: UUID
    ticker: str | None = None
    company_name: str | None = None
    nights: list[EditionCompanyNightOut] = []
    runs: list[EditionNightRunOut] = []
    episodes: list[EditionEpisodeDiffOut] = []


class EditionNightSpanOut(BaseModel):
    """A run of one edition's pages the other does not cover (``n_nights`` pages, ``first`` -> ``last``)."""

    first: date
    last: date
    n_nights: int


class EditionThesisDiffOut(BaseModel):
    """One thesis: the nights compared (``first_night`` -> ``last_night``, the ones BOTH editions cover; null
    when they share none), the pages only one edition holds (``before_only`` / ``after_only`` spans, with
    ``n_outside`` unpaired runs lying wholly there — counted, never compared), the nights its own state differs,
    the matched-episode count, the armed companies with nothing to list, and the companies that changed.
    """

    thesis_id: UUID
    name: str
    archived: bool = False
    first_night: date | None = None
    last_night: date | None = None
    n_nights: int = 0
    n_state_nights: int = 0
    before_only: list[EditionNightSpanOut] = []
    after_only: list[EditionNightSpanOut] = []
    n_outside: int = 0
    n_matched: int = 0
    n_companies_unchanged: int = 0
    companies: list[EditionCompanyDiffOut] = []
    error: str | None = None


class EditionDiffCountsOut(BaseModel):
    """The headline counts over every thesis (company-nights and episodes)."""

    n_theses: int = 0
    n_theses_changed: int = 0
    n_companies_changed: int = 0
    n_thesis_nights: int = 0
    n_state_nights: int = 0
    n_company_nights_changed: int = 0
    n_armed_before_only: int = 0
    n_armed_after_only: int = 0
    n_fields_changed: int = 0
    n_episodes_matched: int = 0
    n_episodes_matched_changed: int = 0
    n_episodes_moved: int = 0
    n_episodes_appeared: int = 0
    n_episodes_vanished: int = 0
    n_episodes_outside: int = 0


class ScoreboardEditionDiffResponse(BaseModel):
    """What changed from the EARLIER edition (``before``) to the LATER one (``after``), computed on read:
    grouped thesis -> company, compared through ``through`` (the earlier of the two editions' last nights)
    from ``first_night``, with the headline ``counts``. Substance only — state, the armed set, verdict,
    grades, exit-by and each episode's score — never card text. ``causes`` (S7) = the later edition was cut
    from the earlier one by the automatic cut, so every change carries a ``cause``."""

    before: ScoreboardEditionOut
    after: ScoreboardEditionOut
    through: date | None = None
    first_night: date | None = None
    counts: EditionDiffCountsOut
    theses: list[EditionThesisDiffOut] = []
    causes: bool = False


class ScoreboardResponse(BaseModel):
    """The Scoreboard: one EDITION scored as-of ``asof`` — Edition 0 is the call-of-record (the record, never
    a recompute); Edition N >= 1 is a stored re-run, read from its frozen pages (``edition`` says which).
    """

    asof: date
    generated_at: str  # known_at honesty stamp (ISO): when this read of the record was taken
    summary: ScoreboardSummaryOut
    theses: list[ScoreboardThesisOut] = []
    edition: ScoreboardEditionOut


class PriceBar(BaseModel):
    """One realized daily OHLCV bar in an episode's price window (the sparkline draws ``close``; the
    full bar rides the wire so a later candlestick is a pure-frontend swap — no second contract change).
    ``close`` is non-null (null-close rows are skipped); ``open``/``high``/``low``/``volume`` are nullable
    per-column — a close-only free-EOD bar surfaces them as ``null``, never invented (invariant #6).
    ``sma50``/``sma200`` are the trailing simple moving averages of ``close``, server-computed over a
    warm-up read so the window's LEFT edge is honest; ``null`` where too little history precedes the bar
    (a young security / early history) — an honest gap the context line simply begins after, never padded.
    """

    d: date
    open: float | None = None
    high: float | None = None
    low: float | None = None
    close: float
    volume: float | None = None
    sma50: float | None = None
    sma200: float | None = None


class InsiderBuyOut(BaseModel):
    """One code-P insider purchase inside an episode's window (Slice A, characters in Band 03 S2c) — an
    overlay chip / event-ledger row.

    ``d`` = the transaction date (``valid_from``, the chip's x-position). TWO honest clocks (the MRVL
    two-clock fix — invariant #6): ``disclosed`` = the real SEC acceptance date (``accepted::date``, when the
    filing became public), ``None`` when unresolved (pre-backfill / unresolvable — the FE renders the
    "ingested" line only, recall-safe #9); ``ingested`` = ``recorded_at::date`` (when OUR pipeline wrote the
    row), rendered as a SECOND line only when it differs from ``disclosed``. On the rebuilt demo a Form 4
    accepted ~2d after its txn but re-ingested in 2026 reads "disclosed 2d later · ingested 326d later" —
    honest, where the old single ``disclosed=recorded_at`` field lied "disclosed 326d". ``aff_10b5_1``
    (TRUE/FALSE/NULL) flags a Rule 10b5-1 pre-scheduled plan (a note rendered only on an explicit TRUE,
    never a different number). Every field traces to a real ``fact_insider_txn`` row; both time axes are
    asof-capped (no-lookahead, #1). A LIVE read gates on ``recorded_at``; a past-asof view reads the PUBLIC
    clock (operator decision 2026-10-21), where ``accepted`` IS the row's gate — so a buy shows only once it
    was public, and ``ingested`` stays bookkeeping.

    ``character`` is the buy's server-side classification (deterministic field predicates — #3, the same
    predicates the NamePanel's open-market screen composes): ``open_market`` means "passed the available
    screens", NEVER "proven discretionary" — a buy with no day-low price context stays ``open_market``;
    ``self_filing`` = the issuer filing a Form 4 on its own stock (labeled, still counted in the panel's
    90d net-flow — that re-base is deferred); ``primary_market`` (an offer-price IPO/PIPE/placement
    subscription) and ``implausible`` (bad source data) are SET-ASIDE rows the panel's open-market figure
    excludes — surfaced grayed + labeled instead of hidden (WB #2), so the ledger shows why a buy did or
    didn't count (#6). The chart's non-set-aside dots reconcile with the panel's net-flow.
    ``internal_transfer`` = a buy matched to a sale between LINKED filers (``domain.insider_internal_transfers``
    — James Kim's AMKR shares moved to his children's partnership): set aside like the call sets it aside;
    ``transfer_with`` names the counterparties. ``other_security`` = the row's own title names a non-common
    security of the issuer (preferred, notes, warrants, rights; ``domain.insider_instrument``) and
    ``above_high`` = priced more than the dial above the day's own high: both set aside, as the call sets them
    aside. ``foreign_ordinary`` = a home-market ordinary line on a US ADR's tape: labeled, still counted in the
    panel's flow (the call screens it), like ``self_filing``.

    ``private_passage`` / ``private_counterparty`` — a buy the filer's OWN footnote says was a private purchase
    (``domain.insider_private_purchases``: a deterministic phrase list, the passage located verbatim — never a
    model). Display only: the buy still counts (a private purchase between unrelated people is real
    conviction); the FE renders the quiet note ("private purchase from Joshua Harley — not on the open
    market"). The counterparty is named only when grounded (a same-day seller on this tape the passage names,
    or the issuer). Both ``None`` when no passage is located.
    """

    d: date
    insider_name: str | None = None
    insider_role: str | None = None
    shares: float | None = None
    usd: float | None = None
    aff_10b5_1: bool | None = None
    disclosed: date | None = (
        None  # SEC acceptance date; None = unresolved -> FE falls back to "ingested" (#9)
    )
    ingested: (
        date  # recorded_at::date — our ingest time; the second "ingested" line when it differs
    )
    character: Literal[
        "open_market",
        "self_filing",
        "primary_market",
        "implausible",
        "internal_transfer",
        "foreign_ordinary",
        "other_security",
        "above_high",
    ]
    transfer_with: list[str] | None = None  # the counterparties of an internal transfer; else None
    private_passage: str | None = (
        None  # the filer's private-purchase footnote, verbatim; None = none located
    )
    private_counterparty: str | None = None  # grounded counterparty of that purchase, or None


class InsiderSellOut(BaseModel):
    """One code-S insider sale inside an episode's window (Slice B — the sell mirror of
    ``InsiderBuyOut``): an overlay chip / event-ledger row.

    Same shape and the same two honest clocks as the buy (``d`` = transaction date; ``disclosed`` =
    ``accepted::date``, ``None`` when unresolved → the FE falls back to the "ingested" line, #9;
    ``ingested`` = ``recorded_at::date``), both time axes asof-capped (no-lookahead #1, the
    ``recorded_at`` gate like every fact table).

    ``character`` is the sale's server-side classification via the CALL side's sell screen
    (``signals.insider_sell._screen`` — deterministic field predicates, #3), wire-mapped
    (``self`` → ``self_filing``, ``foreign`` → ``foreign_ordinary``): ``kept`` = what the risk
    detector's cluster counts; ``planned`` (an explicit 10b5-1 True — near-noise), ``self_filing``
    (the issuer transacting its own stock), ``below_low`` (a discounted secondary — a different risk
    family), ``implausible`` (bad source data), and ``foreign_ordinary`` (a home-market ordinary line
    mis-filed on the ADR's tape) are SCREENED rows — surfaced grayed + labeled instead of hidden
    (WB #2), so the ledger shows why a sale did or didn't count (#6).

    DIAL-MIRROR CAVEAT: the labels are classified with ``DEFAULT_CONFIG`` pinned — a deployment
    running non-default insider dials could show characters that drift from the call's actual cluster
    screens. The display rail's accepted posture; labels only, never the detector's math.

    ``internal_transfer`` = a sale matched to a buy between LINKED filers (``domain.insider_internal_transfers``
    — a transfer within the filer group, never insider supply), screened like the call screens it;
    ``transfer_with`` names the counterparties (``None`` on every other sale). ``other_security`` = the row's
    own title names a non-common security of the issuer (preferred, notes, warrants, rights), screened.
    """

    d: date
    insider_name: str | None = None
    insider_role: str | None = None
    shares: float | None = None
    usd: float | None = None
    aff_10b5_1: bool | None = None
    disclosed: date | None = None  # SEC acceptance date; None -> FE falls back to "ingested" (#9)
    ingested: date  # recorded_at::date — our ingest time
    character: Literal[
        "kept",
        "planned",
        "self_filing",
        "below_low",
        "implausible",
        "foreign_ordinary",
        "other_security",
        "internal_transfer",
    ]
    transfer_with: list[str] | None = None  # the counterparties of an internal transfer; else None


class CorporateEventOut(BaseModel):
    """One stored 8-K filing inside an episode's window (Slice B) — an overlay chip / ledger row.

    ``d`` = ``valid_from`` = ``filed`` (an 8-K is knowable exactly when EDGAR disseminates it, so the
    one event clock plus ``ingested`` suffices — no separate ``disclosed``). ``items`` is the SEC's
    own item-code list; ``None`` = not-yet-resolved, rendered honestly as "items unresolved", never
    dropped (#9). ``url`` is the EDGAR filing-index URL (#6). EVERY stored 8-K in the window rides —
    there is NO server-side item cut (loudness is a display concern; a cut would be a silent filter).
    Both time axes are asof-capped (no-lookahead #1)."""

    d: date
    form: str
    items: list[str] | None = None  # None = not-yet-resolved (honest), never invented
    url: HttpUrlOut  # None when the stored link is not a safe http(s) URL
    ingested: date


class ActivistStakeOut(BaseModel):
    """One stored 13D/G-family filing about the episode's security (Slice B) — an overlay chip /
    ledger row.

    ``d`` = ``valid_from`` = ``filed`` (knowability — never the in-document event date). ``form`` is
    verbatim, BOTH naming eras (``SC 13D`` / ``SCHEDULE 13D`` / amendments / the 13G family).
    Unresolved identity ships null and the row is KEPT (#9): ``filer_name`` / ``filer_cik`` ``None``
    = identity unresolved; ``pct_owned`` ``None`` = pre-structured era / unparsed. 13G rows ride too —
    the fire policy (13D-family originals only) lives in the detector; the FE mirrors it as display
    weight (13G-family grayed-passive), never as an omission. ``url`` is the EDGAR filing-index URL
    (#6). Both time axes are asof-capped (no-lookahead #1). ``holder`` names a 13D-family original the
    call's holder screen sets aside: ``"control holder"`` (a filer row of the filing reports 50% or more
    of the class) or ``"insider"`` (a filer is an officer or director of the company on its own Form 4s)
    — it stays on the ledger, grayed, and does not fire; ``None`` for every other row."""

    d: date
    form: str
    filer_name: str | None = None  # None = identity unresolved — kept, never dropped (#9)
    filer_cik: str | None = None
    pct_owned: float | None = None  # structured cover percentOfClass; None = unparsed
    url: HttpUrlOut  # None when the stored link is not a safe http(s) URL
    ingested: date
    # "control holder" / "insider" = set aside by the call's holder screen (does not fire); None otherwise
    holder: Literal["control holder", "insider"] | None = None


class ScoreboardPriceWindowOut(BaseModel):
    """One episode's realized daily OHLCV series over ``[start, end]``, CAPPED at ``asof`` server-side —
    the drawer sparkline's on-demand read (Slice 3, extended in Slice A, widened in Slice B). It is the
    SAME asof-capped window the scorer runs (``PgRealizedPrices`` — ``bars_between`` shares
    ``closes_between``'s cap/known_at), exposed on request rather than embedded in the ledger payload.
    Each bar also carries ``sma50``/``sma200`` context, and four dated event families ride beside the
    bars, ALL under the identical two-axis no-lookahead discipline (valid_from window + the
    ``recorded_at`` knowability gate): ``insider_buys`` (code-P purchases, each carrying its
    server-classified ``character``, set-aside rows riding grayed-and-labeled rather than hidden — Band
    03 S2c), ``insider_sells`` (the code-S mirror, Slice B), ``corporate_events`` (every stored 8-K —
    no server-side item cut), and ``activist_stakes`` (the 13D/G tape, unresolved identity shipped as
    null, never dropped). Invariant #1: no bar with ``d > asof`` and no event recorded after the as-of
    is ever returned, whatever ``end`` the client passes. ``source`` names the fact table the bars came
    from (invariant #6). ``start`` is the EFFECTIVE relevance floor the server computed
    (``max(thesis.created_at − 365d, first_bar)``), NOT the requested start — the loaded extent the
    FE numbers the overlay universe over (Slice A R1).
    """

    thesis_id: UUID
    security_id: UUID
    start: date  # the effective relevance floor (R1), not the requested start
    end: date
    asof: date
    source: str
    bars: list[PriceBar] = []
    insider_buys: list[InsiderBuyOut] = []
    insider_sells: list[InsiderSellOut] = []  # Slice B — additive, defaulted
    corporate_events: list[CorporateEventOut] = []  # Slice B — additive, defaulted
    activist_stakes: list[ActivistStakeOut] = []  # Slice B — additive, defaulted


class EpisodeOperatorOut(BaseModel):
    """The operator's answer to an arm episode: took (with the operator's own prices/return —
    ``inferred`` marks a close used where no fill price was logged) or passed (no prices; the
    episode's own outcome sits beside it). No delta fields — v2."""

    action: Literal["took", "passed"]
    decision_id: UUID
    decision_date: date
    reason: str | None = None
    thesis_level: bool = False
    entry_price: float | None = None
    entry_inferred: bool = False
    exit_price: float | None = None
    exit_inferred: bool = False
    exit_date: date | None = None
    running: bool = False
    operator_return: float | None = None


class OperatorSpanOut(BaseModel):
    """An off-record take→close span (answering no armed episode), with the stance FROZEN on the
    take row at logging time. ``override`` = entered while the platform said not-armed — the
    gate's logged override, now carrying its outcome."""

    take_id: UUID
    take_date: date
    security_id: UUID | None = None
    ticker: str | None = None
    thesis_level: bool = False
    call_state_at_take: str | None = None
    call_verdict_at_take: str | None = None
    override: bool = False
    close_id: UUID | None = None
    close_date: date | None = None
    running: bool = False
    entry_price: float | None = None
    entry_inferred: bool = False
    exit_price: float | None = None
    exit_inferred: bool = False
    exit_date: date | None = None
    operator_return: float | None = None
    reason: str | None = None


def _operator_out(op: EpisodeOperator | None) -> EpisodeOperatorOut | None:
    if op is None:
        return None
    return EpisodeOperatorOut(**op.model_dump())


def _operator_span_out(s: OperatorSpan, tickers: Mapping[UUID, str | None]) -> OperatorSpanOut:
    return OperatorSpanOut(
        ticker=tickers.get(s.security_id) if s.security_id else None, **s.model_dump()
    )


class ScoreboardReplayThesisOut(BaseModel):
    """One thesis's replayed, scored arm episodes — the `/backtest` run ledger's per-thesis slice (the name
    survives from the Scoreboard's replay-alongside panel, retired by editions S8). Platform track only:
    decision capture post-dates history, so the operator column is structurally absent, not empty.
    """

    thesis_id: UUID
    name: str
    ticker: str | None = None
    basket_size: int = 0
    episodes: list[ScoreboardEpisodeOut] = []


class MemberDisplaySignalsOut(BaseModel):
    """One resolved basket member's read-only indicators. ``signals: []`` = nothing computable at
    this asof (e.g. no ingested bars yet) — an honest empty, the member still shows."""

    security_id: UUID
    ticker: str | None = None
    signals: list[DisplaySignal] = []


class DisplaySignalsResponse(BaseModel):
    """Read-only per-name display indicators, re-derived from the bitemporal facts at ``asof``.

    Display-only tape context beside the call — NEVER a SignalEvent, never an input to the call,
    and never recorded: a day-varying field on the recorded domain CallCard would break the daily
    cron's ``record_if_changed`` idempotency (one appended calls row per night), so indicators ride
    this compute-on-read endpoint instead. See ``docs/DISPLAY_SIGNALS.md``.
    """

    thesis_id: UUID
    asof: date
    # THESIS-LEVEL theme-breadth thrust (§1.1) — the share of resolved basket members at/above their 50d
    # SMA plus the 20-bar surge (the loud "thrust" state, #7). DISPLAY-only, never a SignalEvent / call
    # input (#4); ``None`` when the thesis has no resolved members. Rides the SAME ``DisplaySignal`` wire
    # the per-name members use (``headline.key`` = ``thrust`` | ``quiet`` | ``unknown``), so the FE renders
    # it with the generic display block — the FE chip that reads it is a later step.
    breadth: DisplaySignal | None = None
    # THESIS-LEVEL supersector RS rollup (§1.3) — "which theme is leading the market": the resolved
    # members grouped by BusinessSupersector, each with a count of how many LEAD (RS vs SPY at a fresh
    # 13-week high). DISPLAY-only (#4), same generic ``DisplaySignal`` wire (``kind`` = ``sector_rs``,
    # ``headline.key`` = ``leading`` | ``quiet`` | ``unknown``, one metric per supersector). ``None`` when
    # the basket is empty OR no benchmark tape is ingested yet (RS uncomputable — an honest absence).
    sector_rs: DisplaySignal | None = None
    members: list[MemberDisplaySignalsOut] = []


# --- Backups (Slice 4): the operator DB-snapshot button — create + list + retain (NEVER restore) ---
# Defined BEFORE the Admin ops block so BackupOut is in scope for AdminStatusOut.last_backup (below).


class BackupOut(BaseModel):
    """One snapshot as a value-free file listing — ``name`` (``alphadeck-<UTC>[-<label>].sql``),
    ``bytes`` (file size), ``created_at`` (parsed from the filename timestamp, UTC), and ``labeled``
    (a named dump: kept 90 days, or while among the newest 20 labeled, rather than in the rolling
    keep-N). Computed on read from the backups directory; writes nothing."""

    name: str
    bytes: int
    created_at: datetime
    labeled: bool


class BackupsOut(BaseModel):
    """The snapshot list — newest first. A pure directory read; an unreadable/foreign entry is skipped
    fail-open (the run-log read discipline)."""

    backups: list[BackupOut] = []


class BackupCreateIn(BaseModel):
    """The optional create body. A ``label`` marks a NAMED snapshot (a deliberate recovery point like
    ``pre-migration``), which retention keeps 90 days, or while it is among the newest 20 labeled dumps;
    omit it for a rolling nightly-style dump."""

    label: str | None = None


class BackupJobRef(BaseModel):
    """The 202 kick-off body — the snapshot started as a background JOB (``pg_dump`` runs ~30-90s). Poll
    ``GET /admin/backup/jobs/{job_id}`` for the result."""

    job_id: str
    status: Literal["running", "done", "failed"]


class BackupJobStatus(BaseModel):
    """The poll body. ``done`` carries the finished snapshot as ``result`` (the same ``BackupOut`` the
    list shows — the ``.sql`` on disk is the durable record regardless); ``failed`` carries an
    operator-facing ``error``. A 404 on the poll = unknown / expired / restart-wiped job — the FE shows a
    visible "lost from view", never an infinite spinner."""

    job_id: str
    status: Literal["running", "done", "failed"]
    result: BackupOut | None = None
    error: str | None = None


# --- Admin ops surface (Slice 1): freshness/health READS + the explicit "run now" trigger ---


class AdminAuditCheckOut(BaseModel):
    """One check of a pass's nightly SELF-AUDIT (V1, ``pipeline/self_audit.py``), as the artifact recorded
    it. ``ok`` is ``true`` (checked, holds), ``false`` (checked, FAILS — it paged and makes the verdict
    ``unhealthy``) or ``null`` (NOT APPLICABLE to that pass — e.g. a daytime manual pass cannot leave the
    night's on-time row; never read as a pass). ``detail`` is plain English with counts and short ids, never
    a thesis name."""

    check: str
    ok: bool | None = None
    detail: str = ""


class AdminRunEnvOut(BaseModel):
    """The NON-SECRET environment a pass ran under (I2), as its artifact recorded it: the clock config as
    values (``tz`` = the container ``TZ``, ``market_tz``, ``run_at`` = the sidecar's ``RUN_AT``,
    ``cron_at`` = ``Settings.cron_run_at``) and every secret or delivery switch as a set/unset BOOLEAN only —
    no secret value is ever written. ``notifier`` is the class that carried the pass's pages
    (``SlackNotifier`` / ``LogNotifier``). Every field is optional so a partial or future artifact parses.
    """

    tz: str | None = None
    market_tz: str | None = None
    run_at: str | None = None
    cron_at: str | None = None
    user_agent_set: bool | None = None
    slack_webhook_set: bool | None = None
    polygon_api_key_set: bool | None = Field(default=None, title="Massive.com API Key Set")
    heartbeat_url_set: bool | None = None
    notifier: str | None = None


class AdminFundamentalsRefreshOut(BaseModel):
    """The nightly fundamentals refresh on one pass (the run artifact's ``fundamentals_failures`` and the theses'
    ``fundamentals_error``), the name-error way: ``new`` = companies whose refresh failed on this pass and not on
    the pass before that listed them, ``known`` = the rest of tonight's failures (deduped across theses; a 404, no
    companyfacts, and a lock-busy "not refreshed" are not failures), ``thesis_errors`` = theses whose whole refresh
    step raised. What paged is the run row's ``problems`` line.
    """

    new: int = 0
    known: int = 0
    thesis_errors: int = 0


class AdminPassengerFailureOut(BaseModel):
    """One passenger leg after the artifact (the shell sweep, the SPAC radar, the fund radar, platform extraction)
    that failed on a pass (the artifact's ``passenger_failures`` block): ``raised`` = the whole leg raised (its
    one-line ``error``), ``errors`` = its per-item error count, ``samples`` = the first few item error texts.
    """

    leg: str
    raised: bool = False
    error: str | None = None
    errors: int = 0
    samples: list[str] = []


class AdminRunOut(BaseModel):
    """One daily pass, as the run-of-record artifact recorded it (``pipeline/cron_run_log.py`` — the
    field names are the ARTIFACT's, not inventions): counts + outcomes only, value-free. ``healthy`` /
    ``problems`` are ``assess_health`` re-read from the same numbers, so the freeze detector
    (``edgar_fetches_completed == 0`` on a live run over the theses it processed — O5 — or, on an artifact
    that recorded the ratio floor, fewer than that floor of its EDGAR-eligible companies with fresh SEC
    data), withheld calls, thesis errors, and a failed BENCHMARK refresh (the shared SPY/IWM tape
    ``benchmark_rs`` reads — a fail-open passenger leg whose faults used to reach stdout only) surface on
    every row — a bad run can never hide behind a green history. The benchmark counts live on the artifact
    for exactly that reason; a row written before they existed reads clean, never broken. ``mode`` is
    ``"live" | "no-live"`` (the R2 recording-gate signal); ``ran_at`` is the artifact's ``started_at`` (UTC
    ISO). ``catch_up`` = a ``--catch-up`` pass (the sidecar's boot / late-wake catch-up); an artifact
    written before the key existed reads ``False``.

    O5 — ``edgar_fetches`` is the EDGAR pulls the pass ATTEMPTED; ``edgar_fetches_completed`` the ones that
    returned data, which is what the freeze verdict reads (an empty User-Agent once made 255 attempts and
    0 completions, and the attempt count read healthy). ``null`` on an artifact written before O5: that row
    keeps the verdict it was paged under (attempts, with a catch-up exempt wholesale).

    Phase 1B (each ``null`` / empty on an artifact written before it existed — never an alarm by absence):
    ``code_sha`` / ``config_hash`` / ``run_kind`` + ``env`` are the pass's RUN IDENTITY and non-secret env
    fingerprint (I1/I2); ``audit`` is its nightly SELF-AUDIT (V1) — a failed check is a ``problems`` line
    and makes ``healthy`` false; ``name_errors_new`` are the ``"<ticker> (<leg>)"`` labels of names whose
    ingest leg started failing that night (O1 — a ``problems`` line with the benign marker: the thesis
    still recorded) and ``name_errors_known`` the quiet count of names failing the same way as the pass
    before.

    ``skipped`` (M2) = theses a ``--catch-up`` pass left alone because an ON-TIME call-of-record for the
    night already stood (a catch-up never re-records one); ``0`` on every other pass and on an artifact
    written before M2.

    ``split_defects_new`` (T4) are the labels of the split-basis defects that pass flagged as NEW
    (``"<ticker> <kind> x<factor> (<date>)"`` — a ``problems`` line with the benign marker: a vendor tape
    defect, flag only).

    ``split_called_off_new`` (F10) are the labels of the listed splits that a filing the pass read NEWLY called
    off (``"<ticker> <ratio> (<status>, first session <date>): called off by <form> <accession> (filed <date>)"``
    — a ``problems`` line with the benign marker: display only, the steward settles it on the Splits panel); empty
    on a run written before it.

    X5 (measurement only, from the artifact's ``timings`` block — ``pipeline/pass_timings.py``):
    ``pass_total_s`` is the WHOLE pass's wall time, the legs after the per-thesis loop included (unlike
    ``duration_s``, which ends with the loop); ``top_leg`` / ``top_leg_s`` name the leg it spent the most
    time in (``other`` = time no named leg claimed). All ``null`` on an artifact written before X5.

    ``fundamentals_refresh`` counts the nightly fundamentals refresh's failures on that pass (a passenger: the
    call still recorded); ``null`` on a pass that did not evaluate the refresh (``--no-live``, or an artifact
    written before the count existed). What it PAGED (companies failing two passes running, theses whose step
    newly raised) is a ``problems`` line with the benign marker, re-derived from the artifact like the others.

    ``passenger_failures`` lists the legs after the artifact that raised or reported item errors on that pass
    (empty on a clean pass and on an artifact written before the block existed). Never ``problems``, never the
    verdict: the call record is unaffected.
    """

    ran_at: str
    finished_at: str
    duration_s: float
    asof: date
    mode: str
    theses: int
    appended: int
    unchanged: int
    withheld: int
    errored: int
    transitions: int
    edgar_fetches: int
    edgar_fetches_completed: int | None = None
    healthy: bool
    problems: list[str] = []
    catch_up: bool
    code_sha: str | None = None
    config_hash: str | None = None
    run_kind: str | None = None
    env: AdminRunEnvOut | None = None
    audit: list[AdminAuditCheckOut] = []
    name_errors_new: list[str] = []
    name_errors_known: int = 0
    skipped: int = 0
    split_defects_new: list[str] = []
    split_called_off_new: list[str] = []
    pass_total_s: float | None = None
    top_leg: str | None = None
    top_leg_s: float | None = None
    fundamentals_refresh: AdminFundamentalsRefreshOut | None = None
    passenger_failures: list[AdminPassengerFailureOut] = []


class AdminPartialNightOut(BaseModel):
    """One scheduled night the pass did not fully cover (M1): some thesis in that night's roster has no
    call-of-record recorded at/after the night's ``RUN_AT`` and no ``pipeline.backfill`` reconstruction
    either (``pipeline/night_coverage.py``). ``covered`` of ``expected`` theses had a live post-``RUN_AT``
    row; ``reconstructed_only`` of the rest were backfilled (resolved — they alone never make a night
    partial) and ``daytime_only`` have only a pre-``RUN_AT`` row; ``late`` of the ``covered`` ones were
    recorded only after the night's on-time window closed (the next weekday's 06:00 ET EDGAR open — a
    catch-up the next day). Counts only — never a thesis name."""

    asof: date
    covered: int
    expected: int
    reconstructed_only: int = 0
    daytime_only: int = 0
    late: int = 0


class AdminReconstructedNightOut(BaseModel):
    """A scheduled night some of whose theses are covered only by a ``pipeline.backfill`` reconstruction
    (``reconstructed`` of ``expected``), every other thesis having its live post-``RUN_AT`` row. QUIET by
    operator decision (2026-10-16): the backfill is the operator's answer to that hole, so the night is NOT
    partial and never an alarm — it is listed so the reconstruction stays visible (the Scoreboard reports
    such rows and never scores them)."""

    asof: date
    reconstructed: int
    expected: int


class AdminLateOnlyNightOut(BaseModel):
    """One (thesis, night) recorded ONLY LATE (operator decision 2026-10-17): it holds at least one
    non-reconstructed call-of-record recorded at/after the night's on-time window closed (the next weekday's
    06:00 ET EDGAR open — ``pipeline.night_coverage.is_late``) and NO row the Scoreboard would score (no
    non-late, non-reconstructed row — on-time or daytime). The coverage readout counts the late row as
    covering the night (the pass did record it), but the Scoreboard sets late rows aside (L1 — they never
    define an episode), so there the night is a GAP: listed so "covered" here and the gap there reconcile.
    INFORMATIONAL — never an alarm, never the verdict, never paged.

    ``recorded_at`` = the first late row's stamp and ``edgar_open`` = the window end it missed, both in
    market time; ``n_rows`` = late rows on the night. A reconstructed row is never scored, so it does not
    fill the gap beside a late row; a reconstructed-only night holds no late row and is never listed (its
    own marker, ``reconstructed_nights``)."""

    thesis_id: UUID
    thesis_name: str
    asof: date
    recorded_at: datetime
    edgar_open: datetime
    n_rows: int = 1


class AdminRecordOut(BaseModel):
    """The record's freshness vs the LAST EXPECTED scheduled run — never raw ``today - edge``: a
    Friday edge on a Monday morning is CURRENT (no run was due yet), the same edge Monday night is 1
    behind (stale). ``edge is None`` = the record has never begun — a QUIET state (``days_behind``
    None, ``stale`` False), never an alarm on a fresh install.

    ``stale`` / ``days_behind`` are the EDGE check (MAX(asof) vs the last expected run) and keep exactly
    that meaning. ``missed`` / ``missed_asofs`` are the HOLE check: the scheduled weekdays in the last
    ``window_days`` scheduled runs (ending at ``expected_asof``, never before the record began) with no
    call-of-record — a run that fired on the wrong day advances the edge right over the night it skipped,
    invisible to the edge check. ``[]`` / ``0`` on a clean window.

    **COVERED means a post-``RUN_AT`` row (G2c).** A night counts as recorded only if some call-of-record
    for that as-of was ``recorded_at`` at or after that night's ``RUN_AT`` in market time. Mere existence
    was too weak: a pre-open "Run daily now" writes a row for today's as-of off the PRIOR session's bars,
    so a night whose post-close pass then failed used to read as covered. ``daytime_only_asofs`` names the
    as-ofs whose ONLY row is such a daytime one — every one of them also appears in ``missed_asofs``, and
    the detail marks them, because "nothing ran" and "something ran, but not after the close" call for
    different responses. A next-morning catch-up row is recorded after the cutoff and correctly covers the
    night; a ``reconstructed`` row (``pipeline.backfill``) covers it too, unchanged and deliberate.

    **PER-THESIS coverage (M1).** ``missed_asofs`` asks whether ANY row landed after the cutoff — so a pass
    killed after recording 4 of 12 theses read as a covered night (MEASURED 2026-10-12, healthy for ~18 h).
    ``partial_nights`` lists every window night NOT in ``missed_asofs`` where some thesis in that night's
    roster (created before the cutoff, not archived before it) has no row at/after the cutoff — "4 of 12
    theses". A thesis ``pipeline.backfill`` reconstructed is RESOLVED, not missing (operator decision
    2026-10-16 — the backfill is the operator's answer to that hole, so a new miss stands out): a night
    whose only gaps are reconstructed is not partial and lands in ``reconstructed_nights`` instead, a quiet
    count that never changes the verdict. ``[]`` on a clean window; the night a pass is still running for
    (within the run timeout) is left out of both until it finishes.

    **LATE-ONLY thesis-nights (2026-10-17).** A late row COVERS its night here (the pass recorded it), but
    the Scoreboard never scores a late row (L1), so a (thesis, night) with a late row and no row the
    Scoreboard would score reads covered here and a gap there. ``late_only_nights`` names every such pair across the same judged
    window nights (any thesis with rows for them) — informational, never an alarm: it changes neither
    ``reason`` nor the cron verdict.
    """

    edge: date | None
    today: date
    expected_asof: date
    days_behind: int | None
    stale: bool
    reason: str
    missed: int
    missed_asofs: list[date]
    daytime_only_asofs: list[date] = []
    window_days: int
    partial_nights: list[AdminPartialNightOut] = []
    reconstructed_nights: list[AdminReconstructedNightOut] = []
    late_only_nights: list[AdminLateOnlyNightOut] = []


class AdminUnfinishedRunOut(BaseModel):
    """The NEWEST run artifact, when its pass has not finished (M1): the pass writes its artifact with
    ``status: "running"`` at its start and finalizes it at the end, so a ``running`` newest artifact is a
    pass in flight — or, once older than the sidecar's run timeout (``timeout_s``, the C2 ``RUN_TIMEOUT_S``),
    a pass that was KILLED (the VM went down, the timeout fired) and will never finish (``past_timeout``).
    ``crashed`` = an exception escaped the pass (``error`` names it). Either of the dead shapes is a
    ``cron.alarms`` line; a pass still inside its timeout reads ``running``, never an alarm."""

    status: str
    started_at: str
    asof: date
    mode: str
    run_kind: str | None = None
    catch_up: bool = False
    past_timeout: bool = False
    timeout_s: float
    error: str | None = None


class AdminCronOut(BaseModel):
    """The one-word cron verdict + a plain-English detail. ``unhealthy`` (the LAST run froze / errored /
    withheld on total ingest failure / failed to refresh the benchmark tape) is deliberately its own
    LOUD state, peer to ``stale`` — a bad run
    must read as loud as a missing one, never hide behind green (the R1 freeze lesson). A benign
    ``--no-live`` dev run is NOT unhealthy. ``never_ran`` = no run artifact at all (quiet). ``gappy`` =
    the edge is current and the last run clean, but the recent window has a night with NO call-of-record
    (a wrong-day fire) — as loud as ``stale``. Priority: never_ran > unhealthy > stale > gappy > healthy.

    ``alarms`` (Phase 1B) are the STATUS-level alarms that are not one run's health, each a plain-English
    line, and any of them makes the verdict ``unhealthy`` (they are listed even under ``never_ran``): the
    cron's last pass ran with an UNKNOWN ``code_sha``; the cron's sha differs from this backend's own (an
    image left stale by a partial rebuild) or the backend's own is unknown — compared only for a cron pass
    that started after this backend process did, so a full deploy does not read ``unhealthy`` until the
    night's pass confirms it; the last live pass paged
    through the LOG notifier (``SLACK_WEBHOOK_URL`` unset — a bad night pages nobody) or ran with
    ``ALPHADECK_USER_AGENT`` unset; the newest unlabeled DB dump is older than
    ``ALPHADECK_BACKUP_STALE_HOURS`` in schedule time (B4 — only on a stack whose run history shows the cron
    sidecar, where a nightly dump is expected). ``[]`` on a clean stack.

    M1 adds three alarms and one verdict. Alarms: **the last pass did not finish** (the newest artifact still
    reads ``running`` past the run timeout — killed or hung), **the last pass crashed** (``crashed``), and
    **rows without a run artifact** (a night has post-``RUN_AT`` rows but no pass artifact at all for it).
    ``gappy`` now also covers a PARTIAL night (``record.partial_nights``). ``running`` = a pass is in flight
    inside its timeout and nothing else is wrong; its own night is not judged until it finishes, so a
    healthy pass mid-loop never reads partial or stale. Priority: never_ran > unhealthy > stale > gappy >
    running > healthy."""

    status: Literal["healthy", "stale", "never_ran", "unhealthy", "gappy", "running"]
    detail: str
    alarms: list[str] = []


class AdminMassiveRefOut(BaseModel):
    """What Massive.com says of a stale price row's symbol (W6-4) — EVIDENCE for the steward, never a class: the
    row sits in the list it sits in without it. ``symbol`` = the Massive.com symbol it is about; ``read_on`` = the
    market day its ticker overview was read (``null`` = not read yet: at most a few a night, newest stale first);
    ``listed`` = Massive.com lists the symbol (``false`` = "Ticker not found."; ``null`` = not read); ``active``,
    ``type`` (Massive.com's code: ``CS``, ``ADRC``, ``WARRANT`` ...) and ``delisted_utc`` = the overview's;
    ``traded_on`` = the pass's session when Massive.com's grouped bars show the symbol traded (volume > 0).
    Massive.com's words, never paraphrased."""

    symbol: str
    read_on: date | None = None
    listed: bool | None = None
    active: bool | None = None
    type: str | None = None
    delisted_utc: date | None = None
    traded_on: date | None = None


class AdminStaleTapeOut(BaseModel):
    """One basket name whose monitored FEED has stopped: ``edge`` is the latest stored date for that feed
    (``null`` = nothing stored at all), ``thesis`` the thesis it was seen under, and ``kind`` WHICH feed —
    ``price`` (G5a) or ``fund_shares`` (F1).

    Both stop the same silent way — zero rows appended, no error, indistinguishable from a holiday — and
    both are dark until repaired: a stopped price tape (the vendor prices the name under a new symbol after
    a rename, or it delisted) takes every price-driven detector for that name with it (no breakout, no SMA
    flip, no RVOL — and no price-based de-arm), while a stopped fund-shares sample takes an ETF sleeve's
    flow read quiet. The REPAIRS differ, which is why the row says which feed it is: the vendor price
    symbol on the master for a tape, a fund/ticker/source check for a sleeve. A row from an artifact
    written before fund shares were monitored reads ``price``. ``ticker`` may be ``null``; the row still
    renders by ``security_id`` and is never dropped (#9).

    ``closed_at`` (G5b/T1) distinguishes a delisting from a feed gap: when set (a ``price`` row only), it
    is the filing date of the SEC delisting form (25 / 25-NSE / 15-12B / 15-12G) filed NEAR the tape's last
    bar, on a company EDGAR no longer lists under a different symbol, and the name has legitimately stopped
    trading — delisted, acquired, or deregistered — so its tape correctly ENDED and needs no repair. The
    panel renders such a row QUIETLY as "closed — stopped trading <date>", distinct from the loud "stale —
    repair" rows, and it never pages as newly-stale (#7/WB#3). ``null`` (the common case, and every
    ``fund_shares`` row) means a feed gap the operator repairs. The name is never dropped from the monitor
    (#9) — the marker only reclassifies its stopped tape.

    ``renamed`` (T1) marks a REPAIR row whose company EDGAR still lists, under symbols that include neither
    the master ticker nor its vendor price symbol — a rename the price feed has not followed; the panel
    reads "renamed — EDGAR lists <edgar_tickers>". ``edgar_tickers`` is EDGAR's current symbol list as read
    by that pass (``[]`` = EDGAR lists none, ``null`` = not read). Both are display only: nothing adopts the
    symbol (setting the vendor price symbol stays the operator's repair)."""

    security_id: UUID
    ticker: str | None = None
    edge: date | None = None
    thesis: str
    kind: str = "price"
    closed_at: date | None = None
    renamed: bool = False
    edgar_tickers: list[str] | None = None
    # Q8 — the UNPRICEABLE class (a price row with no stored bar ever, neither closed nor renamed) and
    # whether that pass found it ACKNOWLEDGED by the operator (quiet, never paged). Both read false from an
    # artifact written before the keys.
    unpriceable: bool = False
    acknowledged: bool = False
    # W6-3a — the Massive.com tape cross-check on that pass (``pipeline/tape_crosscheck.py``): set on an open price
    # row whose symbol Massive.com shows TRADED on ``massive_traded`` (the pass's session) at ``massive_close`` (its
    # raw close) — a vendor gap, not a rename: the symbol is right and the vendor has no close. ``null`` = no trade
    # on Massive.com, the check off or not run, or an artifact written before it.
    massive_traded: date | None = None
    massive_close: float | None = None
    # W6-4 — what Massive.com says of an open price row's symbol (evidence, never a class); null = nothing known
    # (not read yet, a closed or fund-shares row, or an artifact written before it)
    massive_ref: AdminMassiveRefOut | None = None


class AdminTapeOut(BaseModel):
    """The FEED freshness panel (G5a price tapes · F1 ETF fund shares), read from the newest run artifact
    that actually EVALUATED recency — not a fresh DB scan, so this surface still owns no tables. ``asof`` /
    ``ran_at`` say which pass produced it (the answer is "as of last night", which is the right
    granularity for a nightly feed).

    ``stale_days`` and ``fund_shares_stale_days`` are the thresholds **that pass judged under**, read off
    its artifact rather than live, so the number shown always describes the list shown even if the setting
    changed in between; each feed has its own because their cadences differ (a price tape gets a bar every
    session, while a sleeve's sample carries the source page's own stated as-of date). ``0`` means that
    feed's monitor was disabled for the pass.

    ``stale`` is the full current inventory, one row per feed per security (a name placed in several
    value-chain links appears once; a name stale on both feeds appears once per feed, since the repairs
    differ — each row's ``kind`` says which). A row with ``closed_at`` set is a name that CLOSED (delisted /
    acquired / deregistered), G5b — it stays in this inventory (never dropped, #9) but renders quietly and
    is absent from ``newly_stale``. ``newly_stale`` are the display labels that PAGED that night — the diff
    against the previous evaluated pass, so a known-dead feed does not re-page forever, and a closed tape
    (an expected event, not a feed gap) is never in it (#7/WB#3).
    """

    asof: date
    ran_at: str
    stale_days: int
    fund_shares_stale_days: int = 0
    stale: list[AdminStaleTapeOut] = []
    newly_stale: list[str] = []


class AdminSplitDefectOut(BaseModel):
    """One flagged split-basis defect (T4, ``pipeline/split_basis.py``): a basket name whose STORED price
    tape mixes two split bases, as the pass's scan found it. ``kind``:

    - ``island`` — a run of bars on another basis than both neighbors (a factor-``k`` step and the inverse
      step back, the volume moving the other way): the half-adjusted shape (VWAV 2026-09-15..16);
    - ``cliff`` — a lone UP step whose price stays up and volume stays down by about the same factor: a
      reverse split the vendor never applied to the history before it;
    - ``flap`` — a stored bar whose versions changed basis in BOTH directions (the vendor flipped it and
      flipped it back).

    ``dates`` are the affected bars (at most the 12 most recent; ``events`` is the full count), ``factor``
    the step size (>= 1, e.g. 20 for a 1-for-20 split). Evidence for the operator only: nothing here
    changes a call (whether a price detector should abstain on a flagged name is an open decision).
    """

    security_id: UUID
    ticker: str | None = None
    kind: str
    dates: list[date] = []
    factor: float
    events: int = 0


class AdminSplitSettledOut(AdminSplitDefectOut):
    """A SETTLED flap (``pipeline/split_basis.settle_flap``): the stored history changed basis and back, but
    every night's view reads a single basis — the newest tape has no break, and no night's history view (the
    public clock) reads a lookback on two bases. Named so it stays visible, never paged, never an alarm.
    ``reason`` says how it was judged."""

    reason: str = ""


class AdminSplitOut(BaseModel):
    """The split-basis panel (T4), read from the newest run artifact whose scan EVALUATED — like ``tape``,
    artifact-sourced so this surface still owns no tables. ``asof`` / ``ran_at`` name that pass;
    ``window_days`` is the calendar window it scanned (the widest price lookback on the call path).
    ``defects`` is the full current inventory (one row per name per kind) of the rows some reader sees;
    ``settled`` the flaps no reader sees on two bases (quiet, never counted as a defect); ``newly_flagged``
    the labels that PAGED that night (new since the pass before — a standing defect never re-pages).
    ``error`` is set when the NEWEST live pass's scan could not run (``defects`` then still shows the last
    good inventory, from ``asof``) — a broken monitor is shown, never silently absent."""

    asof: date
    ran_at: str
    window_days: int = 0
    defects: list[AdminSplitDefectOut] = []
    settled: list[AdminSplitSettledOut] = []
    newly_flagged: list[str] = []
    error: str | None = None


class AdminThesisRefOut(BaseModel):
    """A thesis holding a name (``id`` + ``name``) — where the operator goes to remove it from the basket."""

    id: UUID
    name: str


class AdminProbeCandidateOut(BaseModel):
    """One EDGAR-listed symbol for a renamed name, as the nightly splice probe judged it (T2): ``overlap``
    = the dates both its vendor tape and our stored tape carry a close on, ``ratio`` = the MEDIAN of its
    close / ours over them, ``verified`` = at least 5 shared dates with the ratio within 1% (the same
    company's tape under its new symbol). ``bars`` / ``last_bar`` say what the vendor serves under it (whether
    adopting it would extend our tape); ``error`` = its one fetch failed (then nothing else is known).
    For a NEVER-PRICED name (W4-1) there is no stored tape to splice against: ``verified`` is false, with no
    overlap or ratio, and ``listing_class`` is the symbol's class mark by the OTC naming convention
    (``adr`` = a five-letter symbol ending Y, ``ordinary`` = one ending F, a foreign ordinary share; ``null``
    = unknown, and always ``null`` on a renamed name's candidates). A convention, never proof.
    """

    symbol: str
    verified: bool = False
    overlap: int = 0
    ratio: float | None = None
    bars: int = 0
    last_bar: date | None = None
    error: str | None = None
    listing_class: str | None = None


class AdminFormerNameOut(BaseModel):
    """One of EDGAR's ``formerNames`` for the filer (``since`` / ``until`` as ``YYYY-MM-DD``, ``""`` when
    EDGAR omits them) — evidence that the company EDGAR lists under a new symbol is the same filer.
    """

    name: str
    since: str = ""
    until: str = ""


class AdminNameChangeFilingOut(BaseModel):
    """An 8-K carrying item 5.03 (an articles amendment — where a corporate name change is filed)."""

    filed: date
    accession: str


class AdminPriceSymbolChangeOut(BaseModel):
    """One operator price-feed repair (``price_symbol_change``, migration 0046): an ``adopt`` (a probed
    successor), a ``set`` (a symbol the operator typed, validated by one vendor fetch) or an ``undo``. The
    PRIOR and NEW master values ride the row — that is what makes the undo exact. ``basis`` names the
    author (``operator:adopt`` / ``operator:set`` / ``operator:undo``). ``undoable`` (a standing change only)
    = the master still holds this change's new values, so an Undo would restore the prior state exactly;
    ``current_symbol`` is the master's price symbol now."""

    id: UUID
    security_id: UUID
    ticker: str | None = None
    action: str
    prior_symbol: str | None = None
    new_symbol: str | None = None
    prior_basis: str | None = None
    new_basis: str | None = None
    name_changed: bool = False
    prior_name: str | None = None
    new_name: str | None = None
    basis: str
    created_at: datetime
    undoable: bool = False
    current_symbol: str | None = None


class AdminPriceFeedAckOut(BaseModel):
    """One operator acknowledgment of an unpriceable name (``price_feed_ack``): "keep it, unpriced". Active
    = no revoke references it; an active one makes the name QUIET (no page, a quiet count) and its vendor
    404 expected (T3). ``still_unpriceable`` = the latest pass still found the name unpriceable (``False``:
    it has bars now, so the acknowledgment no longer does anything; ``None``: not in that pass's
    inventory)."""

    id: UUID
    security_id: UUID
    ticker: str | None = None
    action: str = "acknowledge"
    reason: str
    basis: str
    created_at: datetime
    still_unpriceable: bool | None = None


class AdminFeedLimitationOut(BaseModel):
    """One KNOWN FEED LIMITATION the operator marked (``price_feed_ack`` ``limited_history``, 0056): the
    price vendor serves no history for the name's symbol — its tape builds one bar per night and can never
    be restated, repaired or backfilled from the vendor. QUIET by design: it pages nothing and quiets
    nothing on the nightly path (a stopped tape on a marked name stays a loud stale row); it only lets the
    readers that would be loud SOLELY because the vendor lacks history say so.

    ``active`` = no revoke names it (``revoked_at`` = when it was undone — an undone mark stays listed,
    grayed, so marking it again is one click). ``vendor_*`` = the vendor pull that evidenced the mark
    (symbol, range, how many bars it returned, the newest); ``tape_stopped`` = the newest pass found the
    name's price tape STALE — a real gap the mark does not excuse (``tape_edge`` = its last stored bar).
    """

    id: UUID
    security_id: UUID
    ticker: str | None = None
    reason: str
    basis: str
    created_at: datetime
    active: bool = True
    revoked_at: datetime | None = None
    vendor_symbol: str | None = None
    vendor_range: str | None = None
    vendor_bars: int | None = None
    vendor_last_bar: date | None = None
    tape_stopped: bool = False
    tape_edge: date | None = None


class AdminRenamedRowOut(BaseModel):
    """A stopped price tape whose company EDGAR lists under another symbol (T1's ``renamed``), with the
    nightly splice probe's verdict on each candidate (T2) and the EDGAR evidence — a pending
    RECOMMENDATION: nothing is applied until the operator clicks Adopt. ``recommended`` = the first
    verified candidate (``null`` = none verified); ``probed`` = the probe judged this row on that pass.
    ``price_symbol`` is the master's price symbol now; ``change`` the standing operator repair for this name
    (an Adopt waiting for the next pass to re-pull, with its Undo), else ``null``."""

    security_id: UUID
    ticker: str | None = None
    edge: date | None = None
    theses: list[AdminThesisRefOut] = []
    edgar_tickers: list[str] = []
    edgar_name: str | None = None
    former_names: list[AdminFormerNameOut] = []
    name_change_filings: list[AdminNameChangeFilingOut] = []
    candidates: list[AdminProbeCandidateOut] = []
    recommended: str | None = None
    probed: bool = False
    price_symbol: str | None = None
    change: AdminPriceSymbolChangeOut | None = None
    # W6-4 — what Massive.com says of the (old) symbol: listed, active, type, delisted date (evidence only)
    massive_ref: AdminMassiveRefOut | None = None


class AdminDeregistrationEventOut(BaseModel):
    """One 8-K-family filing filed in the 45 days up to a Form 15 (W4-2): its form, FILING date and
    accession, the evidence items it carries (1.03 / 2.01 / 3.03 / 5.01; ``[]`` for an 8-K15D5 carrying none)
    and ``item_titles`` — SEC's own titles for them, in order (never a word read from the filing).
    ``filing_url`` = the filing's EDGAR index."""

    form: str
    filed: date
    accession: str
    items: list[str] = []
    item_titles: list[str] = []
    filing_url: HttpUrlOut = None


class AdminDeregistrationOut(BaseModel):
    """A never-priced name's DEREGISTRATION evidence (W4-2): the company's newest Form 15 (15-12B / 15-12G /
    15-15D or a 15F variant: its form, FILING date, accession and EDGAR index link) and the 8-K events filed
    before it (``events``, newest first). Set only when EDGAR lists no symbol for the company. Evidence for
    the steward's removal in the basket editor; nothing is removed or silenced by it."""

    form: str
    filed: date
    accession: str
    filing_url: HttpUrlOut = None
    events: list[AdminDeregistrationEventOut] = []


class AdminUnpriceableRowOut(BaseModel):
    """An UNPRICEABLE basket name (Q8): no stored price bar ever, and neither closed (T1) nor renamed (T2)
    — WONDF's shape. Loud until the operator ratifies one of: set a price symbol (validated by one vendor
    fetch), acknowledge it ("keep it, unpriced"), or remove it from the basket in the editor (``theses``).
    ``vendor_error`` is what the price leg got that night (a 404); ``edgar_tickers`` what EDGAR lists
    (``[]`` = none). ``change`` = a standing operator Set or Adopt (waiting for the next pass, with its
    Undo).

    W4-1 — when EDGAR lists another symbol for the name, the nightly probe fetched each one once
    (``probed``): ``candidates`` carry what the vendor serves and each one's ``listing_class``;
    ``member_class`` is the member's own mark (``adr`` when EDGAR's entity name ends "/ADR" or the symbol
    ends Y, ``ordinary`` when it ends F, ``null`` unknown). ``recommended`` = the first candidate with bars,
    no fetch error, a fresh last bar and the member's own class (``null`` = none). Adopt takes a probed
    candidate with bars; one whose class is known to differ from the member's (the foreign ordinary line
    for an ADR member) needs the request's ``confirm_class``.

    W4-2 — ``deregistered``: when EDGAR lists no symbol for the name and the company filed a Form 15, that
    filing and the 8-K events before it (``AdminDeregistrationOut``); removing the name in the basket editor
    is then the recommended action. ``null`` otherwise.

    W6-4 — ``massive_ref``: what Massive.com says of the symbol (``AdminMassiveRefOut``; evidence only).
    """

    security_id: UUID
    ticker: str | None = None
    theses: list[AdminThesisRefOut] = []
    edgar_tickers: list[str] | None = None
    vendor_error: str | None = None
    price_symbol: str | None = None
    change: AdminPriceSymbolChangeOut | None = None
    member_class: str | None = None
    candidates: list[AdminProbeCandidateOut] = []
    recommended: str | None = None
    probed: bool = False
    deregistered: AdminDeregistrationOut | None = None
    massive_ref: AdminMassiveRefOut | None = None


class AdminFilingRefOut(BaseModel):
    """One filing named as evidence (T7): its form, FILING date, accession and — an 8-K-family form — the
    item codes EDGAR resolved (``[]`` = none)."""

    form: str
    filed: date
    accession: str
    items: list[str] = []


class AdminSuccessorCandidateOut(BaseModel):
    """One CIK SEC's ticker map now assigns the member's symbol to (T7), with the evidence read from ITS
    submissions on that pass: ``matched_on`` = our symbols the map assigns to it; ``entity_name`` /
    ``former_names`` / ``edgar_tickers`` = who EDGAR says it is; ``succession_filings`` = its 8-K12B /
    8-K12G3 (the successor-issuer report). ``recent_foreign_form`` / ``files_domestic_forms`` /
    ``incorporation`` preview the identity an Adopt applies (``identity_read`` false = the successor's
    submissions could not be read that night — then ``error`` says why and the row is not adoptable).
    """

    cik: str
    matched_on: list[str] = []
    entity_name: str | None = None
    edgar_tickers: list[str] = []
    former_names: list[AdminFormerNameOut] = []
    succession_filings: list[AdminFilingRefOut] = []
    identity_read: bool = False
    recent_foreign_form: str | None = None
    files_domestic_forms: bool | None = None
    incorporation: str | None = None
    error: str | None = None


class AdminCikChangeOut(BaseModel):
    """One operator successor-CIK re-point (``security_cik_change``, migration 0049): an ``adopt`` or the
    ``undo`` of one. ``prior_cik`` / ``new_cik`` and ``prior_name`` / ``new_name`` are the headline values;
    the row also stores every touched identity column's prior + new value — what makes the undo exact.
    ``basis`` names the author (``operator:adopt-cik`` / ``operator:undo``). ``undoable`` (a standing adopt
    only) = the master still holds this change's new values; ``current_cik`` is the master's CIK now.
    """

    id: UUID
    security_id: UUID
    ticker: str | None = None
    action: str
    prior_cik: str | None = None
    new_cik: str | None = None
    prior_name: str | None = None
    new_name: str | None = None
    basis: str
    created_at: datetime
    undoable: bool = False
    current_cik: str | None = None


class AdminSuccessorRowOut(BaseModel):
    """A basket member whose company now files under a NEW CIK (T7's detector): the CIK the master holds
    lists no tickers on EDGAR, and SEC's ticker map assigns the member's symbol to another registrant — a
    pending RECOMMENDATION; nothing is applied until the operator clicks Adopt. ``stored_cik`` and the OLD
    CIK's evidence (``old_entity_name``, ``old_former_names``, its ``deregistrations`` — 15-12B / 15-12G /
    15-15D) sit beside each ``candidates`` entry's. ``recommended`` = the one candidate (``null`` when the
    map is ambiguous — shown, not adoptable). ``current_cik`` is the master's CIK now; ``change`` the
    standing operator re-point for this name (an Adopt waiting for the next pass, with its Undo)."""

    security_id: UUID
    ticker: str | None = None
    theses: list[AdminThesisRefOut] = []
    stored_cik: str
    master_name: str | None = None
    old_entity_name: str | None = None
    old_former_names: list[AdminFormerNameOut] = []
    deregistrations: list[AdminFilingRefOut] = []
    candidates: list[AdminSuccessorCandidateOut] = []
    recommended: str | None = None
    current_cik: str | None = None
    change: AdminCikChangeOut | None = None


class AdminPredecessorCandidateOut(BaseModel):
    """One sibling master row (S31): another CIK on our master holding the member's ticker or price symbol.
    ``listed`` = the symbols SEC's ticker map gave that CIK on the pass (``[]`` = none: it no longer trades under
    it, so ``qualifies``; ``null`` = not read). ``entity_name``, ``former_names`` and ``deregistrations`` (its
    Form 15) are evidence read from its submissions when it qualifies; ``error`` says why that read failed.
    """

    cik: str
    security_id: UUID | None = None
    ticker: str | None = None
    master_name: str | None = None
    listed: list[str] | None = None
    qualifies: bool = False
    entity_name: str | None = None
    former_names: list[AdminFormerNameOut] = []
    deregistrations: list[AdminFilingRefOut] = []
    error: str | None = None


class AdminPredecessorLinkOut(BaseModel):
    """One steward predecessor link (``security_predecessor``, migration 0225): a ``link`` or the ``undo`` of
    one. ``predecessor_cik``'s filings read as this security's history while the link stands. ``basis`` names
    the author (``operator:link-predecessor`` for the recommended CIK, ``operator:link-typed`` for a typed one,
    ``operator:undo``). ``current_cik`` is the master's CIK now (a standing link only)."""

    id: UUID
    security_id: UUID
    ticker: str | None = None
    action: str
    predecessor_cik: str
    successor_cik: str
    basis: str
    created_at: datetime
    current_cik: str | None = None


class AdminPredecessorAckOut(BaseModel):
    """The steward's "No link needed" on a predecessor-link row (``predecessor_link_ack``, migration 0234): a flag,
    never a fix (no master column, lineage or fact changes). It names the row by ``security_id``, ``member_cik`` and
    ``succession_accession`` (the newest succession report), so a new succession report reopens the row. ``action``
    is ``acknowledge`` or, on a revoke's answer, ``revoke``; ``actor`` is the steward's email."""

    id: UUID
    security_id: UUID
    ticker: str | None = None
    action: Literal["acknowledge", "revoke"] = "acknowledge"
    member_cik: str
    succession_accession: str
    reason: str
    actor: str
    created_at: datetime
    revokes: UUID | None = None


class AdminPredecessorAckIn(BaseModel):
    """Why no predecessor link is needed (REQUIRED: the acknowledgment is the steward's statement)."""

    reason: str = Field(min_length=1, max_length=500)


PredecessorQuietReason = Literal["stale_report", "own_history"]


class AdminPredecessorRowOut(BaseModel):
    """A member that is a SUCCESSOR ISSUER with no linked predecessor (S31): its own submissions list a
    succession report (``succession_filings``: 8-K12B / 8-K12G3), so its company's earlier filings sit under a
    predecessor's CIK and every reader keyed by its CIK sees a company born on the succession date. A pending
    RECOMMENDATION: nothing links until the steward confirms. ``recommended`` = the one sibling row whose CIK SEC's
    ticker map no longer lists (``null`` = predecessor unknown: the steward types the CIK). ``member_cik`` is the
    CIK the pass saw; ``current_cik`` the master's now; ``linked`` the standing link once confirmed.

    RELEVANCE (computed by the pass from the member's own submissions, no extra request): ``relevant`` = its newest
    succession report is inside the ``relevance_days`` window before the pass's asof (rule 1); ``own_history`` = its
    own periodic report filed before that report (rule 2: its history is already on its own CIK);
    ``history_window_short`` = EDGAR's recent list starts after that report, so rule 2 could not tell (the row stays
    loud); ``exit_filing`` = its own Form 15 / 25 filed on or after it (the oldest; ``latest_exit_filing`` the
    newest), so ``wrong_direction``: it looks like the predecessor (loud, never quiet by the rules, no Link
    recommendation), unless ``reporting_after_exit`` is set: its own periodic report filed after the newest exit
    form while it still lists a ticker, so the exit form retired a class, not the company, and does not count (the
    row then follows rules 1 and 2). ``quiet_reason`` = ``stale_report`` or
    ``own_history`` when the rules quiet it (``null``: loud). ``acknowledgment`` = the steward's active "No link
    needed" on this row's key. ``owed`` = no link stands, no acknowledgment, and ``quiet_reason`` is null. A row from
    a pass before these rules reads ``relevant`` true with no evidence, so it stays owed until the next pass.
    """

    security_id: UUID
    ticker: str | None = None
    theses: list[AdminThesisRefOut] = []
    member_cik: str
    master_name: str | None = None
    succession_filings: list[AdminFilingRefOut] = []
    candidates: list[AdminPredecessorCandidateOut] = []
    recommended: str | None = None
    current_cik: str | None = None
    linked: AdminPredecessorLinkOut | None = None
    relevant: bool = True
    relevance_days: int | None = None
    quiet_reason: PredecessorQuietReason | None = None
    wrong_direction: bool = False
    own_history: AdminFilingRefOut | None = None
    exit_filing: AdminFilingRefOut | None = None
    latest_exit_filing: AdminFilingRefOut | None = None
    reporting_after_exit: AdminFilingRefOut | None = None
    history_window_short: bool = False
    acknowledgment: AdminPredecessorAckOut | None = None
    owed: bool = True


class AdminPriceRepairsOut(BaseModel):
    """The "Price feed repairs" panel (T2 + Q8 + T3 + T7): one place for every feed decision the operator
    owes or has made. The INVENTORY (``renamed`` / ``unpriceable`` / ``closed``) comes from the newest
    finished, full-roster live run artifact that evaluated recency (``asof`` / ``ran_at``); the DECISIONS are
    read LIVE from the append-only repair logs, so a click shows at once: an acknowledged name moves from
    ``unpriceable`` to ``acknowledged``, an Adopt shows as the row's ``change`` with its Undo. Read-only.

    - ``renamed`` — loud: the splice-probed successors, each with Adopt (and Undo once adopted);
    - ``unpriceable`` — loud: never priced, not acknowledged — Set symbol / Acknowledge / Remove;
    - ``acknowledged`` — QUIET: every active acknowledgment, each revocable;
    - ``closed`` — QUIET: names that stopped trading (T1) — no repair; their vendor 404 is expected (T3);
    - ``applied`` — every STANDING operator price-symbol change, each with its Undo (the inverse stays
      visible after the repair healed the tape and the name left the inventory, WB#1);
    - ``expected_misses`` — how many vendor 404s that pass excused as expected (closed / acknowledged);
    - ``successor`` (T7) — loud: members whose company now files under a NEW CIK (the filing legs read the
      dead one), each with its recommended successor to Adopt (and Undo once adopted). From the newest
      finished, full-roster live artifact whose successor scan RAN (``successor_asof``);
    - ``cik_applied`` (T7) — every STANDING successor-CIK re-point, each with its Undo (WB#1);
    - ``predecessor`` (S31) — successor issuers with no linked predecessor, each with its recommended
      predecessor CIK (or none: the steward types it) to link. From the same scanned pass as ``successor``. A row
      is loud only while ``owed``; one the relevance rules or the steward's "No link needed" quiet stays listed
      with its reason (WB#2);
    - ``predecessor_linked`` (S31) — every STANDING predecessor link, each with its Undo (WB#1);
    - ``limitations`` (0056) — QUIET: the known feed limitations ("the vendor serves no history"), the
      newest mark per name — active ones with their Undo, then undone ones (grayed, "Mark again").
    ``probe_error`` = the rename probe failed on that pass (``renamed`` rows then carry no verdict);
    ``successor_error`` = the newest live pass's successor scan failed (its rows then are the last good
    pass's, or none).
    """

    asof: date | None = None
    ran_at: str | None = None
    probe_evaluated: bool = False
    probe_error: str | None = None
    renamed: list[AdminRenamedRowOut] = []
    unpriceable: list[AdminUnpriceableRowOut] = []
    acknowledged: list[AdminPriceFeedAckOut] = []
    closed: list[AdminStaleTapeOut] = []
    applied: list[AdminPriceSymbolChangeOut] = []
    expected_misses: int = 0
    successor_asof: date | None = None
    successor_evaluated: bool = False
    successor_error: str | None = None
    successor: list[AdminSuccessorRowOut] = []
    cik_applied: list[AdminCikChangeOut] = []
    predecessor: list[AdminPredecessorRowOut] = []
    predecessor_linked: list[AdminPredecessorLinkOut] = []
    limitations: list[AdminFeedLimitationOut] = []


class AdminPriceSymbolIn(BaseModel):
    """The operator's chosen vendor symbol (an Adopt of a probed candidate, or a typed Set).
    ``confirm_class`` (Adopt on a never-priced name only) = the steward checked the price basis and adopts a
    listing whose class mark differs from the member's (the foreign ordinary line for an ADR member);
    absent or ``null`` reads as not confirmed (optional, so existing callers send ``{symbol}`` unchanged);
    ignored by Set and by a renamed name's Adopt."""

    symbol: str = Field(min_length=1, max_length=24)
    confirm_class: bool | None = None


class AdminAcknowledgeIn(BaseModel):
    """Why the operator keeps an unpriceable name unpriced (optional — a default reason is stored)."""

    reason: str | None = Field(default=None, max_length=500)


class AdminFeedLimitationIn(BaseModel):
    """Why the operator marks a name's price feed as a known limitation (REQUIRED — the mark is the
    operator's statement, so it carries the operator's words; blank is refused)."""

    reason: str = Field(min_length=1, max_length=500)


class AdminSuccessorCikIn(BaseModel):
    """The successor CIK the operator adopts (T7) — digits, with or without the zero padding; it must be
    the CIK the nightly detector recommended for the name."""

    cik: str = Field(min_length=1, max_length=16)


class AdminPredecessorLinkIn(BaseModel):
    """The predecessor CIK the steward links (S31): digits, with or without the zero padding. When the pass
    recommended one it must be that CIK; when it recommended none (predecessor unknown) the steward types it.
    """

    cik: str = Field(min_length=1, max_length=16)


class AdminEditionsNightlyOut(BaseModel):
    """The Scoreboard editions' nightly page job (editions S5), as ONE plain-English line from its newest
    APPLIED run artifact (``data/edition_runs``): which edition, which night it paged, how many theses, any held
    for history still loading, and the self-check — e.g. "Edition 1 · page for Oct 23 added · 10 theses ·
    self-check passed". Backend-authored copy (the FE renders, never composes). ``attention`` is true only when
    the self-check found a real mismatch or the job crashed — the one case worth a louder line."""

    line: str
    ran_at: datetime
    night: date | None = None
    attention: bool = False


class AdminMasterRefreshOut(BaseModel):
    """The weekly company-list refresh (``python -m pipeline.populate_master --live --apply``), as ONE
    plain-English line from its newest APPLIED run artifact (``data/master_runs``) — e.g. "Company list ·
    refreshed Oct 25 · 298 new · 23 renames · 0 conflicts". Backend-authored copy (the FE renders, never
    composes). ``attention`` is true only when the run left a CONFLICT (a ticker another company holds — not
    applied) or failed: the one case worth a louder line.

    ``conflicts`` lists those unapplied changes, from the newest FINISHED run (``refreshed_on``); when the newest
    run failed, ``conflicts_from`` names the finished run they come from. ``conflicts_error`` says why the live
    overlay (the current rows, baskets, tapes, the successor scan and the steward's actions) could not be read; the
    rows then carry what the run recorded alone. ``renames`` lists the steward's standing renames, each with its
    Undo (it stays after its conflict clears). ``attention`` is true while an OWED conflict stands (touching a live
    basket, neither acknowledged nor renamed) or when the newest run failed."""

    line: str
    ran_at: datetime
    attention: bool = False
    refreshed_on: date | None = None
    conflicts_from: date | None = None
    conflicts: list[AdminMasterConflictOut] = []
    conflicts_error: str | None = None
    renames: list[AdminTickerChangeOut] = []


ConflictReading = Literal[
    "possible_successor",
    "holder_renamed_away",
    "listed_twice",
    "held_by_basket_row",
    "held_by_delisted_row",
    "held",
]


class AdminConflictHolderOut(BaseModel):
    """One company already holding the ticker a company-list change wanted: a master row of another CIK, or
    (``security_id`` null) another CIK in SEC's own file. ``listed_in_file`` / ``lists_ticker`` are what SEC's
    file said on that run (is the CIK in it; does it list this ticker under that CIK too), ``null`` for a run
    written before they were recorded. ``cards`` (live cards holding the row), ``current_ticker``,
    ``current_cik`` and ``last_bar`` are read now."""

    cik: str | None = None
    security_id: UUID | None = None
    ticker: str
    name: str | None = None
    listed_in_file: bool | None = None
    lists_ticker: bool | None = None
    cards: int = 0
    current_ticker: str | None = None
    current_cik: str | None = None
    last_bar: date | None = None


class AdminConflictSuccessorOut(BaseModel):
    """The nightly successor-CIK scan (T7) names this conflict's CIK for a holder: ``recommended`` (Adopt waits
    on Price feed repairs) or ``adopted`` (a standing Adopt; the conflict clears at the next refresh).
    """

    holder_security_id: UUID
    holder_ticker: str | None = None
    state: Literal["recommended", "adopted"]


class AdminConflictAckOut(BaseModel):
    """The steward's acknowledgment of one company-list conflict ("seen, keep as is"): a flag, never a fix (it
    writes nothing to the company list). ``action`` is ``acknowledge`` or, on a revoke's answer, ``revoke``;
    ``actor`` is the steward's email."""

    id: UUID
    action: Literal["acknowledge", "revoke"] = "acknowledge"
    key: str
    ticker: str
    reason: str
    actor: str
    created_at: datetime
    revokes: UUID | None = None


class AdminTickerChangeOut(BaseModel):
    """One steward rename of a company-list conflict (``security_ticker_change``): our row moved from
    ``old_ticker`` to ``new_ticker``, the ticker SEC's file gives its CIK, through the refresh's own writers.
    ``pinned`` = the rename pinned the price leg to the old ticker (stored bars, no price symbol), as every refresh
    rename does. ``current_ticker`` is the row now; ``undoable`` = the row still holds the rename's values, so its
    Undo is exact. On an undo's answer ``action`` is ``undo``."""

    id: UUID
    security_id: UUID
    action: Literal["rename", "undo"] = "rename"
    old_ticker: str
    new_ticker: str
    cik: str | None = None
    pinned: bool = False
    actor: str
    created_at: datetime
    current_ticker: str | None = None
    undoable: bool = False


class AdminConflictAckIn(BaseModel):
    """Acknowledge one conflict: its ``key`` as the status read gave it, and the steward's reason (required)."""

    key: str = Field(min_length=1, max_length=2000)
    reason: str = Field(min_length=1, max_length=500)


class AdminConflictRenameIn(BaseModel):
    """Apply one conflict's unapplied rename: its ``key`` as the status read gave it (a stale key is a 409)."""

    key: str = Field(min_length=1, max_length=2000)


class AdminMasterConflictOut(BaseModel):
    """One change the company-list refresh did NOT apply because another company holds the ticker
    (``securities/master_refresh.py`` rule 4). ``kind``, ``cik``, ``ticker``, ``old_ticker``, ``security_id``,
    ``name``, ``holders`` and ``detail`` are the run's own record; ``first_seen`` / ``refreshes_seen`` count the
    finished runs it has stood through (``null`` for a run written before they were stamped).

    ``reading`` is a deterministic label from exact identifiers, for display only (never a verdict), first match
    wins: ``possible_successor`` (the successor scan names this CIK for a holder), ``holder_renamed_away`` (the
    same run renamed every holder row off the ticker: clears at the next refresh), ``listed_twice`` (SEC's file
    lists the ticker under a holder's CIK too), ``held_by_basket_row`` (a holder sits in a live basket),
    ``held_by_delisted_row`` (every holder's CIK is out of SEC's file), else ``held``.

    ``touches_basket`` is true when this CIK's rows or a holder sit in a live basket now; ``cards`` counts this
    CIK's live cards. ``current_ticker`` / ``last_bar`` are the run's row (a rename's) now; ``moved_since`` is true
    when that row or a holder no longer holds the ticker the run saw (the next refresh re-checks).

    The steward's actions (S28 PR 2): ``key`` names this conflict exactly (``ack_key``: kind, CIK, tickers, our row
    and every holder), what an acknowledgment or a rename posts back. ``acknowledgment`` is the active one for this
    key; ``renamed`` the standing steward rename of our row onto this ticker. ``owed`` = touches a live basket and
    neither is set: the panel's loud rows and the tab's count. ``rename_offer`` = the steward may apply the
    refresh's own rename here: a rename read ``held_by_delisted_row`` whose rows have not moved, read with the
    overlay, and whose holders have no live tape of their own (a bar within ``tape_stale_days``)."""

    kind: str
    cik: str
    ticker: str
    old_ticker: str | None = None
    security_id: UUID | None = None
    name: str | None = None
    detail: str = ""
    holders: list[AdminConflictHolderOut] = []
    first_seen: date | None = None
    refreshes_seen: int | None = None
    reading: ConflictReading = "held"
    touches_basket: bool = False
    cards: int = 0
    current_ticker: str | None = None
    last_bar: date | None = None
    moved_since: bool = False
    successor: AdminConflictSuccessorOut | None = None
    key: str = ""
    owed: bool = False
    acknowledgment: AdminConflictAckOut | None = None
    renamed: AdminTickerChangeOut | None = None
    rename_offer: bool = False


class AdminPlatformExtractionOut(BaseModel):
    """Background extraction of the shared share counts and cash/burn (V2 W3), as ONE plain-English line: the
    newer of the nightly pass's ``platform_extraction`` block (``data/cron_runs``) and the newest backfill,
    onboarding or by-hand run (``data/extraction_runs``) — e.g. "Shared facts · Nov 14: 42 extracted: 31 applied,
    6 to the steward, 5 nothing found · 2 failed (ACME: SEC unreachable) · 118 still due · 84 SEC requests ·
    3m 12s". Backend-authored copy (the FE renders, never composes). ``attention`` is true only when a company
    failed, the run itself failed, a company waits after repeated failures, or never-extracted companies are held
    back until the first backfill: the cases worth a louder line. ``run_kind`` says which run it is.
    """

    line: str
    ran_at: datetime
    run_kind: str
    attention: bool = False


class AdminMissingCloseOut(BaseModel):
    """One company with no stored close for ``session`` (``pipeline/missing_closes.py``) — on the night's quiet
    list, or (``loud``) an older session's close still missing after a later session's pass. ``edge`` is its
    newest stored bar at that pass; ``reason`` is ``no_bar`` (the price leg ran clean — the vendor had no close
    yet), ``fetch_error`` (the leg failed; ``error`` keeps its message) or ``not_ingested`` (another writer held
    the company). ``usual_late`` marks a company late at the night's run on most of its recent sessions
    (``late_nights`` of ``judged_nights``); ``otc`` a company the master lists on the OTC venue — a KNOWN vendor
    issue (OTC closes often arrive a night late). ``ticker`` may be null; the row renders by id (#9).
    """

    security_id: UUID
    ticker: str | None = None
    session: date
    edge: date | None = None
    reason: str
    error: str | None = None
    loud: bool = False
    usual_late: bool = False
    late_nights: int = 0
    judged_nights: int = 0
    otc: bool = False


class AdminArrivedCloseOut(BaseModel):
    """A close that was missing at an earlier pass and is now stored — "late, arrived". ``lag_h`` is the hours
    from the pass that first found it missing to the bar's first ``recorded_at`` (our store's own bookkeeping
    of when the feed delivered — never a history gate)."""

    security_id: UUID
    ticker: str | None = None
    session: date
    lag_h: float
    otc: bool = False


class AdminTapeCrosscheckRowOut(BaseModel):
    """One company the Massive.com tape cross-check names (``pipeline/tape_crosscheck.py``). ``kind``: ``disagree``
    (both have a bar for the session and they differ past the tolerance and by more than a cent; ``split_shaped`` =
    the ratio sits near a listed split's factor, ``split`` names it), ``vendor_gap`` (Massive.com traded it, we have
    no close), ``no_trade`` (we have a bar, Massive.com shows no trade: a placeholder on a halt, or a symbol it
    writes differently) or ``unmapped`` (no symbol to look up). ``ours`` = our newest stored close, ``massive`` =
    Massive.com's raw close on our tape's scale, ``ratio`` = ours / massive, ``symbol`` = the Massive.com symbol
    read, ``otc`` = Massive.com's venue flag."""

    security_id: UUID
    ticker: str | None = None
    kind: str
    symbol: str | None = None
    ours: float | None = None
    massive: float | None = None
    volume: float | None = None
    ratio: float | None = None
    split_shaped: bool = False
    split: str | None = None
    otc: bool = False


class AdminTapeCrosscheckOut(BaseModel):
    """The Massive.com TAPE CROSS-CHECK (W6-3a) on the same pass as the missing-close flag: one grouped raw-bars
    read a night, compared with the stored closes — a monitor (no tape write, never paged, never the cron
    verdict). ``status`` is the read's (``on``, ``off`` = no key or switched off, ``not_served`` = Massive.com had
    not served the session yet, ``uncached``, ``failed``, ``not_run``) with its ``note``; ``error`` = the check
    itself failed. ``line`` is the backend-authored quiet line; ``disagree_line`` names the disagreements;
    ``stale_lines`` one line per open stale price row whose symbol traded on Massive.com that session ("a vendor
    gap, not a rename"). The counts are per class; ``rows`` carry every named company with its ``kind``.
    """

    session: date | None = None
    status: str
    note: str | None = None
    error: str | None = None
    massive_status: str | None = None
    tolerance: float | None = None
    judged: int = 0
    compared: int = 0
    disagree: int = 0
    vendor_gap: int = 0
    no_trade: int = 0
    unmapped: int = 0
    line: str
    disagree_line: str | None = None
    stale_lines: list[str] = []
    rows: list[AdminTapeCrosscheckRowOut] = []


class AdminMissingClosesOut(BaseModel):
    """MISSING CLOSES (operator decision 2026-10-23) — did every live basket company get the session's close
    by the night's run? Read from the newest finished live run artifact that ran the check (a file read, no
    DB). ``line`` is the QUIET nightly line (backend-authored: "21 of 679 companies had no close for Oct 23 at
    the night's run (17 OTC, a known issue) · usually arrive with the next night's pull", or "not judged" on a
    session with no SPY/IWM close); ``missing`` the companies behind it; ``arrived`` the late closes that
    arrived since the previous check (quiet). ``loud_lines`` / ``still_missing`` are the LOUD flag — one line
    per older session whose close is still missing after a later session's pass ("2 companies still have no
    close for Oct 21: X, Y"); it persists until the bar arrives or the tape goes stale (the stopped-feed list
    takes over). Never paged and never the cron verdict. ``error`` = the check could not run on that pass.
    """

    asof: date
    ran_at: str
    session: date | None = None
    is_session: bool = False
    judged: int = 0
    line: str
    missing: list[AdminMissingCloseOut] = []
    still_missing: list[AdminMissingCloseOut] = []
    loud_lines: list[str] = []
    arrived: list[AdminArrivedCloseOut] = []
    error: str | None = None
    # W6-3a — the same pass's Massive.com tape cross-check (null = an artifact written before it)
    crosscheck: AdminTapeCrosscheckOut | None = None


class AdminEditionsCutOut(BaseModel):
    """The automatic cut (editions S7), as ONE line for seven days after it published the newest Scoreboard
    edition — e.g. "Edition 2 · rule change: … · includes data that arrived since Edition 1 · 37
    company-nights changed". Backend-authored copy. ``attention`` is true when no declared rule explains the
    change (an unexplained change, which also paged)."""

    line: str
    published_at: datetime
    number: int
    attention: bool = False


class AdminNightlyPassengerOut(BaseModel):
    """One passenger leg that failed on the newest finished live pass: ``raised`` = the whole leg raised,
    ``errors`` = its item error count, ``passes`` = how many finished live passes running it has failed (``since``
    = the as-of of the oldest of them), ``sample`` = the leg's error, else its first item error. Lenient: built from
    stored artifacts."""

    leg: str
    raised: bool = False
    errors: int = 0
    passes: int = 1
    since: date | None = None
    sample: str | None = None


class AdminNightlyCompanyOut(BaseModel):
    """One company a fundamentals data flag holds today: ``since`` = the as-of the flag dates from, ``error`` = the
    refresh error on one line (refresh failed), ``last_clean`` = the as-of it last read clean (newly missing).
    ``beyond_walk`` (newly missing) = no clean read is in the recent run artifacts Admin reads, but fundamentals rows
    are stored for the company: ``since`` is then the oldest 404 those artifacts hold ("at least since"). ``ticker``
    and ``cik`` come from the company list, else the artifact; null when neither has one. Texts are one bounded line.
    """

    security_id: str
    ticker: str | None = None
    cik: str | None = None
    since: date | None = None
    error: str | None = None
    last_clean: date | None = None
    beyond_walk: bool = False


class AdminNightlyNonSessionOut(BaseModel):
    """The newest catch-up or scheduled-shape run that met a non-session date (``pipeline.daily`` exit 4), shown for
    seven days: ``shape`` = ``scheduled`` / ``catch-up`` / ``retry``; ``at`` = when it ran (UTC); ``run_kind`` =
    ``cron`` for the sidecar, ``manual`` for a person, null on an entry written before it was recorded.
    """

    asof: date | None = None
    at: datetime
    shape: str | None = None
    run_kind: str | None = None


class AdminNoSecFactsCompanyOut(BaseModel):
    """One company with no SEC fundamentals now: ``ticker`` and ``cik`` from the company list (null when it has none).
    ``decided`` = the permanent reason of the steward's standing Stale companies decision (``deregistered``,
    ``delisted``, ``wound_down``, ``succeeded``), which keeps a company whose companyfacts went missing off the loud
    block; null when none stands. One bounded line."""

    security_id: str
    ticker: str | None = None
    cik: str | None = None
    decided: str | None = None


class AdminNoSecFactsOut(BaseModel):
    """The companies whose every listing in the newest run artifacts is a 404 from SEC's companyfacts: SEC has no
    fundamentals for them (``fundamentals_failures.no_facts``). A fact, not a fault: a quiet count, never an alarm.
    A company whose clean listing aged out of the walk is counted here too."""

    count: int = 0
    companies: list[AdminNoSecFactsCompanyOut] = []


class AdminNightlyIssuesOut(BaseModel):
    """What about the nightly pass is true NOW (``pipeline/nightly_issues.py``), derived on read from the newest run
    artifacts, the Settings and the non-session record; every field empty or null when fine, and the whole block
    null when nothing is. Never a cron verdict, never paged.

    ``passenger_failures`` = the passenger legs that failed on the newest finished live pass whose late steps
    finished (``asof``), each with how many such passes running. ``late_steps_unfinished_asof`` = the newest finished
    live pass's late steps did not finish and its run timeout has passed.
    ``thesis_fundamentals_errors`` = how many theses' whole fundamentals step raised, each judged on the newest pass
    that evaluated the refresh and ran that thesis (a catch-up's skipped theses keep their earlier verdict); the
    as-of is the newest deciding pass's. A count, never a card name.
    ``fundamentals_not_evaluated_since`` = a thesis's newest passes did not evaluate the fundamentals refresh; the
    as-of since which. ``refresh_failed`` and ``newly_missing`` = the companies the data flags
    ``fundamentals_refresh_failed`` and ``fundamentals_newly_missing`` hold today. ``cron_at_fallback`` = the
    configured ``ALPHADECK_CRON_AT`` (``cron_at_configured``, one line of at most 40 characters) is not a valid
    ``HH:MM``, so the sidecar runs at 22:30. ``non_session`` = the newest catch-up or scheduled-shape run on a
    non-session date, within the last seven days. ``read_error`` = some part of this block could not be read: that
    part reads as empty, the rest is shown.
    """

    asof: date | None = None
    passenger_failures: list[AdminNightlyPassengerOut] = []
    thesis_fundamentals_errors: int = 0
    thesis_fundamentals_errors_asof: date | None = None
    fundamentals_not_evaluated_since: date | None = None
    refresh_failed: list[AdminNightlyCompanyOut] = []
    newly_missing: list[AdminNightlyCompanyOut] = []
    cron_at_fallback: bool = False
    cron_at_configured: str | None = None
    non_session: AdminNightlyNonSessionOut | None = None
    late_steps_unfinished_asof: date | None = None
    read_error: bool = False


class AdminStatusOut(BaseModel):
    """The admin page's one-GET summary: record freshness + the newest run + the cron verdict + the
    newest DB snapshot + the feed-freshness panel. READ-ONLY — the endpoint owns no tables and writes
    nothing (test-proved; the ``last_backup`` join is a pure directory read, and ``tape`` is read from
    the run artifacts). ``last_backup`` is ``None`` = the quiet "no snapshots yet" state; ``tape`` is
    ``None`` until a pass has evaluated feed recency (the quiet "not looked yet" state).

    ``backend_sha`` is this backend's OWN ``Settings.image_sha`` (``null`` = built without ``GIT_SHA``) and
    ``cron_sha`` the ``code_sha`` the newest CRON-kind run artifact recorded (``null`` = unknown, or no
    cron pass has recorded its identity yet) — the pair the identity alarm compares (I1). The latest
    self-audit rides ``last_run.audit``.

    M1: ``last_run`` is the newest FINISHED pass (a pre-M1 artifact counts as finished); when the newest
    artifact is a pass that has not finished, ``unfinished_run`` describes it (``null`` otherwise).

    ``split_defects`` (T4) is the split-basis panel — ``null`` until a finished live pass has scanned (a
    partial catch-up counts: the scan reads the whole basket union); a defect is a FEED problem (flag
    only), so it never changes ``cron.status``.

    ``price_repairs`` (T2 + Q8 + T3 + T7) is the "Price feed repairs" panel — renamed names with their
    splice-verified successors to Adopt, unpriceable names to Set / Acknowledge / Remove, members whose
    company now files under a successor CIK to Adopt, the quiet closed and acknowledged names, and every
    standing operator repair with its Undo. A feed matter, never the cron verdict.

    ``splits_needs_review`` (split plan S1) is how many splits on the split list one source could not settle
    (one source only, a disagreement, an extractor abstain) — the "Splits" panel (``GET /admin/splits``) holds
    them. ``null`` when the count could not be read; never a cron verdict.

    ``insider_holds_owed`` (bad dates step 3) is how many held insider rows are OWED a steward decision — the
    "Held insider rows" panel (``GET /admin/insider-holds``) holds them; quiet at 0. ``null`` when the count could
    not be read; never a cron verdict.

    ``fundamentals_set_aside`` (migration 0062) is how many stored fundamentals versions are set aside — the
    revenue rows the data-quality screen would have refused, stored before it existed, which every read skips
    (``python -m pipeline.set_aside_fundamentals``). A quiet line; ``null`` when the count could not be read.

    ``editions_nightly`` (editions S5) is the Scoreboard editions' nightly page job's one line, from its newest
    applied run artifact; ``null`` until that job has run (a directory read — no DB). Never a cron verdict.

    ``missing_closes`` (2026-10-23) is the missing-closing-price flag: the night's quiet count line and, loud,
    any older session's close still missing after a later session's pass; ``null`` until a live pass has run
    the check (a file read — no DB). Never paged, never a cron verdict.
    ``editions_cut`` (editions S7) is the automatic cut's one line for seven days after it published the
    newest edition (a DB read of that edition); ``null`` otherwise. Never a cron verdict.
    ``master_refresh`` is the weekly company-list refresh's one line, from its newest applied run artifact
    (``data/master_runs``; a directory read), with the conflicts the newest finished run left unapplied, overlaid
    by SELECTs of the rows they name; ``null`` until it has run. Never a cron verdict.
    ``platform_extraction`` (V2 W3c) is background extraction's one line: the newer of the nightly pass's block
    and the newest backfill / onboarding / by-hand run (directory reads — no DB); ``null`` until one has run.
    Never a cron verdict.

    ``data_tenant_theses`` (auth PR 2) is how many ``thesis`` rows sit under the DATA tenant ``...0001``. It
    should be 0: a card belongs to a workspace (migration 0078 moved the founding operator's cards out), and a
    card left on the data tenant is read by no workspace. The Admin page shows one loud line when it is not 0.

    ``platform_rows_in_workspaces`` (V2 W0b) is how many ``fact_shares_outstanding`` plus ``fact_cash_burn`` rows
    sit under any tenant but the data tenant. V2 reads both from the data tenant only, so it should be 0 once
    ``python -m pipeline.v2_cutover move-platform-facts --apply`` has run; the Admin page shows one loud line
    naming that command when it is not. Fail-open (0 when the count could not be read).

    ``oauth_clients`` (migration 0080) counts the registered OAuth clients, static and self-registered; ``null``
    when the count could not be read. Read-only, never a cron verdict.

    ``nightly_issues`` is the standing "Nightly issues" block (``AdminNightlyIssuesOut``): what about the nightly
    pass is true now, each item up while it is true; ``null`` when nothing is. Never a cron verdict.
    ``fundamentals_no_sec_facts`` is the quiet count of companies SEC has no fundamentals for (a fact, outside that
    block); ``null`` when there are none.

    A thesis NAME belongs to its workspace: wherever this status names a thesis outside the caller's own
    workspace (the feed-freshness panel, the late-only nights) it reads ``workspace <8 hex> · thesis <8 hex>``;
    tickers and security ids stay.
    """

    record: AdminRecordOut
    last_run: AdminRunOut | None = None
    cron: AdminCronOut
    last_backup: BackupOut | None = None
    tape: AdminTapeOut | None = None
    backend_sha: str | None = None
    cron_sha: str | None = None
    unfinished_run: AdminUnfinishedRunOut | None = None
    split_defects: AdminSplitOut | None = None
    price_repairs: AdminPriceRepairsOut | None = None
    splits_needs_review: int | None = None
    insider_holds_owed: int | None = None
    fundamentals_set_aside: int | None = None
    editions_nightly: AdminEditionsNightlyOut | None = None
    missing_closes: AdminMissingClosesOut | None = None
    editions_cut: AdminEditionsCutOut | None = None
    master_refresh: AdminMasterRefreshOut | None = None
    platform_extraction: AdminPlatformExtractionOut | None = None
    data_tenant_theses: int = 0
    platform_rows_in_workspaces: int = 0
    oauth_clients: AdminOAuthClientsOut | None = None
    nightly_issues: AdminNightlyIssuesOut | None = None
    fundamentals_no_sec_facts: AdminNoSecFactsOut | None = None


class AdminRunsOut(BaseModel):
    """The run history — parsed run-of-record artifacts, newest first. An unreadable artifact is
    SKIPPED fail-open (a corrupt night never blanks the history)."""

    runs: list[AdminRunOut] = []


class AdminRunJobRef(BaseModel):
    """The 202 kick-off body — the daily pass started as a background JOB (a cold pass runs ~65 min;
    held open it would 504 at the proxy). Poll ``GET /admin/run-daily/jobs/{job_id}`` for the result.
    """

    job_id: str
    status: Literal["running", "done", "failed"]


class AdminRunJobStatus(BaseModel):
    """The poll body. ``done`` carries the finished pass as ``result`` (the same ``AdminRunOut`` shape
    the run history shows — the pass also wrote the durable artifact + calls rows itself); ``failed``
    carries an operator-facing ``error``. A 404 on the poll = unknown / expired / restart-wiped job —
    the FE shows a visible "lost from view" and points at the run history, never an infinite spinner.
    """

    job_id: str
    status: Literal["running", "done", "failed"]
    result: AdminRunOut | None = None
    error: str | None = None


class SpacMatchOut(BaseModel):
    """One thesis's term-set hits against one radar filing (SPAC Radar, slice 2) — a RECOMMENDATION
    (INVARIANTS #10): display-only provenance, it changes nothing until the operator clicks an
    action. The matched term STRINGS by tier (the ``matched_terms`` idiom); ``truncated`` = the
    document was capped before matching (no silent caps — a cap must never read as "no match")."""

    thesis_id: UUID
    thesis_name: str
    signal_terms: list[str]
    broad_terms: list[str]
    truncated: bool = False


class SpacEventOut(BaseModel):
    """One blank-check TRANSITION filing on the radar tape (SPAC Radar, slice 1) plus its read-time
    ``deal_state`` (derived from the CIK's FULL event history — searching → announced → terminated |
    completed; announcement and termination are a PAIR, a dead deal never reads live). ``items`` =
    8-K item codes when resolvable (None = unknown → the state derive ignores the filing). A DA is
    a LEAD, not a live name: the target is pre-liquidity and the deal can die — the state chip is
    the honest frame. ``in_basket_of`` = theses already holding this security (drives the
    reversible added-toggle)."""

    cik: str
    ticker: str | None = None
    company_name: str
    security_id: UUID | None = None
    form: str
    items: list[str] | None = None
    filed: date
    accession: str
    url: HttpUrlOut  # None when the stored link is not a safe http(s) URL
    deal_state: Literal["searching", "announced", "terminated", "completed"]
    in_basket_of: list[UUID] = Field(default_factory=list)
    in_inbox_of: list[UUID] = Field(default_factory=list)
    matches: list[SpacMatchOut] = Field(default_factory=list)


class RadarSpacOut(BaseModel):
    """The SPAC Radar tape (``GET /radar/spac``): the latest version of each transition filing in
    the window, newest first, with per-CIK deal state and per-thesis term matches. Pull-only and
    quiet by design (#7 — a blank check is maximally early); every row links its filing (#6)."""

    events: list[SpacEventOut]
    window_days: int
    shells_known: int


class SpacAttachRequest(BaseModel):
    """Body for ``POST /radar/spac/attach`` / ``.../detach`` — one radar name, one thesis. The
    server resolves the CIK to the canonical master row and derives ``surfaced_terms`` from the
    stored matches (never client-supplied provenance)."""

    thesis_id: UUID
    cik: CikIn


class SpacAttachOut(BaseModel):
    """The attach/detach receipt. ``added`` / ``removed`` say what actually happened; ``already``
    marks the idempotent no-op (the member was already in the basket). Reversible by design
    (workbench principle #1): attach ⇄ detach round-trips to the prior state."""

    thesis_id: UUID
    security_id: UUID | None = None
    ticker: str | None = None
    added: bool = False
    already: bool = False
    removed: bool = False
    # V2 W7b: an attach that ADDED the company starts its data load the way a promote does
    # (``app.routers.workbench.start_member_load``): the fast-lane job, or the onboarding queue and why. Both null on
    # an idempotent attach, a detach, or when the kick failed open.
    ingest: PromoteIngestRef | None = None
    onboarding: PromoteOnboardingRef | None = None


# --- the fund launch radar (docs/FUND_RADAR.md) — display only, never a call input -------------------


class FundNameHitOut(BaseModel):
    """One name-read hit: a card company's ticker or cleaned name found in a fund's name. ``token`` is what
    matched (provenance); ``link`` is the value-chain link the company sits in on that card."""

    ticker: str
    link: str | None = None
    token: str
    via: Literal["ticker", "company_name"]


class FundMatchOut(BaseModel):
    """One card's reads of one fund (a RECOMMENDATION, #10: it changes nothing until the operator acts).
    ``tier`` is the theme read's tier ("signal" when any SIGNAL term hit, else "broad") or null when only the
    name read hit."""

    thesis_id: UUID
    thesis_name: str
    tier: Literal["signal", "broad"] | None = None
    signal_terms: list[str] = Field(default_factory=list)
    broad_terms: list[str] = Field(default_factory=list)
    name_hits: list[FundNameHitOut] = Field(default_factory=list)
    in_etfs: bool = False
    in_inbox: bool = False


class FundStageOut(BaseModel):
    """A fund's launch stage as dates (null = not reached by the as-of): derived on read from stored facts, never
    stored. ``ticker`` and ``listed`` are the nights WE first saw a symbol in SEC's fund ticker file and the
    Nasdaq directory (neither file carries a date)."""

    filed: date | None = None
    effective: date | None = None
    ticker: date | None = None
    listed: date | None = None
    current: Literal["filed", "effective", "ticker", "listed"]


class FundOut(BaseModel):
    """One fund (a series some filing announced as new). ``in_etfs`` is set only on the per-card route: a basket
    row in that card's ETFs link already holds one of the fund's symbols."""

    key: str
    series_id: str | None = None
    name: str
    stage: FundStageOut
    symbols: list[str] = Field(default_factory=list)
    matches: list[FundMatchOut] = Field(default_factory=list)
    in_etfs: bool = False


class FundFilingOut(BaseModel):
    """One filing on the fund tape (the filing that FIRST announced its funds as new), with those funds. The
    batch filing (dozens of single-stock wrappers) is ONE row."""

    accession: str
    form: str
    trust: str
    public_date: date
    url: HttpUrlOut  # None when the stored link is not a safe http(s) URL
    private_to_public: bool = False
    funds: list[FundOut]


class FundTapeCountsOut(BaseModel):
    """The whole window's counts (always the full window, whatever ``matched_only`` hides): the UI's "N more"."""

    filings: int
    funds: int
    matched_funds: int
    unmatched_funds: int
    private_held_back_funds: int = 0
    private_held_back_filings: int = 0


class RadarFundsOut(BaseModel):
    """``GET /radar/funds``: one row per FILING, newest first by public date, each with its funds and every card
    each fund fits. Pull-only and quiet; every row links its filing (#6)."""

    filings: list[FundFilingOut]
    counts: FundTapeCountsOut
    window_days: int
    include_private: bool
    matched_only: bool


class FundLaunchCountsOut(BaseModel):
    """One card's fund-launch counts, by FILING and by SPONSOR (never by fund, so one batch cannot look like a
    wave), split by tier. ``signal_filings`` / ``broad_filings`` count filings whose best theme tier is that
    one; ``name_filings`` counts filings with a name hit."""

    filings: int
    sponsors: int
    funds: int
    signal_filings: int
    broad_filings: int
    name_filings: int


class FundLaunchesOut(BaseModel):
    """``GET /theses/{id}/fund-launches``: this card's matching fund launches as of a night. Only filings public by
    ``asof``, inside ``asof - days``..``asof``; stages derived only from facts public by ``asof`` (invariant #1).
    Each filing holds only the funds that match this card."""

    thesis_id: UUID
    asof: date
    window_days: int
    counts: FundLaunchCountsOut
    filings: list[FundFilingOut]
    # the earliest night a symbol file's rows are visible by ``asof`` (ticker and listing dates mean "first seen
    # by us", so none is earlier than this); null when no symbol has been seen yet
    symbol_history_since: date | None = None


class FundAttachRequest(BaseModel):
    """Body for ``POST /radar/funds/attach`` / ``.../detach``: one fund symbol, one card. The symbol is stripped,
    uppercased and must be 1 to 12 letters, digits, dots or hyphens, starting with a letter or digit (else 422).
    """

    thesis_id: UUID
    symbol: TickerIn


class FundAttachOut(BaseModel):
    """The attach/detach receipt (reversible, workbench principle #1). ``already`` marks the idempotent attach
    no-op; ``removed`` is false when the fund was not in the card's ETFs link."""

    thesis_id: UUID
    security_id: UUID | None = None
    ticker: str | None = None
    added: bool = False
    already: bool = False
    removed: bool = False
    # V2 W7b: an attach that ADDED the company starts its data load the way a promote does
    # (``app.routers.workbench.start_member_load``): the fast-lane job, or the onboarding queue and why. Both null on
    # an idempotent attach, a detach, or when the kick failed open.
    ingest: PromoteIngestRef | None = None
    onboarding: PromoteOnboardingRef | None = None


# --- Radar V2: Send to Build Studio Inbox, New IPOs, and Lifecycle Alerts ----------------------------


class RadarInboxRequest(BaseModel):
    """Body for ``POST /radar/send-to-inbox`` and ``POST /radar/remove-from-inbox``.

    Queues (or removes) a Radar row into a card's Build Studio Inbox without mutating the live basket
    (Invariant #10: operator-clicked; WB#1: reversible)."""

    thesis_id: UUID
    source: Literal["spac", "fund", "ipo"]
    security_id: UUID | None = None
    cik: CikIn | None = None
    ticker: TickerIn | None = None
    company_name: Line
    accession: Line | None = None
    form: Line | None = None
    filed: RequestDate | None = None
    url: UrlText | None = None
    signal_terms: Annotated[list[Term], MaxLen(100)] = Field(default_factory=list)
    broad_terms: Annotated[list[Term], MaxLen(100)] = Field(default_factory=list)


class RadarInboxOut(BaseModel):
    """Receipt for ``POST /radar/send-to-inbox`` and ``POST /radar/remove-from-inbox``."""

    thesis_id: UUID
    candidate_id: UUID | None = None
    security_id: UUID | None = None
    state: str | None = None
    tier: Literal["2A", "2B", "3A"]
    badge: str
    added: bool = False
    already: bool = False
    removed: bool = False


class IpoMatchOut(BaseModel):
    """One live card's term-set hits against a New IPO issuer (Signal vs. Broad kept separate)."""

    thesis_id: UUID
    thesis_name: str
    signal_terms: list[str] = Field(default_factory=list)
    broad_terms: list[str] = Field(default_factory=list)


class IpoEventOut(BaseModel):
    """One genuine S-1/F-1 New IPO row (secondary offerings, shells, and ETFs suppressed)."""

    security_id: UUID
    cik: str | None = None
    ticker: str | None = None
    company_name: str
    sector: str | None = None
    form: str
    filed: date
    accession: str
    url: HttpUrlOut
    snippet: str | None = None
    in_basket_of: list[UUID] = Field(default_factory=list)
    in_inbox_of: list[UUID] = Field(default_factory=list)
    matches: list[IpoMatchOut] = Field(default_factory=list)


class IpoTapeCountsOut(BaseModel):
    """Whole-window counts for ``GET /radar/ipos`` (unchanged when ``matched_only=true``)."""

    total: int
    matched: int
    signal_matched: int
    unmatched: int


class RadarIposOut(BaseModel):
    """``GET /radar/ipos``: genuine recent IPOs matched against live cards in the caller's workspace."""

    events: list[IpoEventOut]
    counts: IpoTapeCountsOut
    window_days: int
    matched_only: bool


class RadarLifecycleAlertOut(BaseModel):
    """One cross-card Thesis Gardener lifecycle or 10-K mention-drop alert."""

    thesis_id: UUID
    thesis_name: str
    security_id: UUID
    ticker: str | None = None
    company_name: str
    segment: str | None = None
    event_kind: Literal[
        "bankruptcy_8k",
        "delisting_form25",
        "deregistration_form15",
        "merger_close_8k",
        "feed_stopped",
        "mention_drop",
    ]
    severity: Literal["high", "medium", "low"]
    form: str | None = None
    accession: str | None = None
    detected_date: date
    summary: str
    url: HttpUrlOut = None
    build_path: str


class RadarLifecycleOut(BaseModel):
    """``GET /radar/lifecycle``: cross-card roll-up of Thesis Gardener alerts in the caller's workspace."""

    alerts: list[RadarLifecycleAlertOut]
    counts_by_kind: dict[str, int] = Field(default_factory=dict)
    total: int
    window_days: int


# --- /backtest (B6) — the research surface's wire shapes --------------------------------------------
# ARTIFACT-SERVED, like the Scoreboard's replay panel: a run is written by a CLI and the API only reads
# the JSON it left behind. `available` is the ONLY required field on the two envelopes, so
# `BacktestRunsResponse(available=False)` is a complete, valid 200 — which is what makes the route
# available BY DATA AVAILABILITY, with no build flag anywhere. Where no store is mounted the page
# renders one quiet line (dev/sig mount the live store, prod a frozen archive).


class BacktestRunSummaryOut(BaseModel):
    """One registry row — enough to pick a run without opening it."""

    run_id: str
    # The curve this run is a point of (S1). Once a point is N window runs, the registry holds dozens of
    # rows per sweep and this is the only thing in it that says which belong together — `sweep.json` is
    # latest-only, so the grouping has to live on the rows themselves.
    pass_id: str | None = None
    created_at: str
    hypothesis: str | None = None
    decision_rule: str | None = None
    config_short: str
    config_hash: str
    clock: str
    known_at_mode: str
    window_start: str
    window_end: str
    n_theses: int = 0
    n_episodes: int = 0
    dials_moved: list[str] = Field(default_factory=list)
    # The VALUE each moved dial took — the SIBLING of `dials_moved`, so the picker can name a run's arm
    # ("liveness = 90") off the registry row alone. A run written before this field carries none, and the
    # default fills in.
    dial_values: dict[str, Any] = Field(default_factory=dict)


class BacktestRunsResponse(BaseModel):
    available: bool
    runs: list[BacktestRunSummaryOut] = Field(default_factory=list)
    # "count your trials", per DIAL: how many runs in the registry have moved each one. Derived on read,
    # so it can never fall out of date with the registry it summarizes.
    dial_trials: dict[str, int] = Field(default_factory=dict)


class BacktestLedgerOut(BaseModel):
    """The run's episode ledger — the PER-THESIS drill-down, in the Scoreboard's own wire vocabulary.

    It reuses `ScoreboardReplayThesisOut` / `ScoreboardEpisodeOut` deliberately: the rows ARE replayed,
    scored arm episodes, and re-declaring a parallel shape would give the two surfaces two definitions
    of the same row and let their renderers drift. The front end therefore renders this through the
    same ledger components the Scoreboard's own ledger uses.

    A DRILL-DOWN, never a ranking: theses come back in NAME order (fixed by the writer), which is the
    one ordering that cannot be read as a leaderboard (invariant #4). The pooled view above it carries
    no thesis identifier at all; this is where a reader checks a pooled number against its own rows.

    Its metrics are the run's own, over the ELIGIBLE set only (matured + non-censored — the Scoreboard's
    rule), which is a smaller set than the pooled panel scores. The two are never pooled into one
    number, and the banner says so."""

    banner: str = ""
    min_n: int = 0
    n_theses: int = 0
    n_episodes: int = 0
    n_censored: int = 0
    n_eligible: int = 0
    metrics: list[ScoreboardMetricOut] = Field(default_factory=list)
    theses: list[ScoreboardReplayThesisOut] = Field(default_factory=list)


class BacktestRunResponse(BaseModel):
    """One run: what it IS (the manifest), what it FOUND pooled, and its episodes for the drill-down.

    The manifest and the pooled report are served as THEMSELVES — the artifact's own models, published
    straight onto the wire. They were designed to be read (that is what a manifest is for), the route is
    read-only, and re-declaring ~60 fields here would only create a second place for the artifact's
    shape to drift from itself.

    `episodes` stays an untyped pass-through, deliberately and for the opposite reason: the front end
    reads exactly the BREADTH fields off it (co-arm counts, the Key-1 source, the confirmation grade),
    those fields ride THIS response rather than widening the Scoreboard's `ScoredEpisode`, and a run
    written by an older or newer engine must degrade to missing fields rather than fail validation on a
    read-only research surface."""

    available: bool
    run_id: str | None = None
    manifest: BacktestManifest | None = None
    pooled: PooledReport | None = None
    episodes: list[dict[str, Any]] = Field(default_factory=list)
    ledger: BacktestLedgerOut | None = None
    # BACKEND-AUTHORED, rendered verbatim (the `ingest_note` precedent): the front end must not compose
    # or edit these, so the caveat cannot drift between the artifact and the page.
    labels: list[str] = Field(default_factory=list)


class BacktestSweepResponse(BaseModel):
    """One sweep curve.

    `sweep.json` at the store root is LATEST-ONLY and is what comes back when nothing is selected — a
    bookmark from before the curves were addressable still resolves. With a selection it is the KEPT copy
    under `sweeps/`, which is what makes a pass's other curves reachable: a six-dial pass wrote six, and
    five of them were unreachable the instant the sixth landed.

    The curve itself rides as an opaque object on purpose. It is the sweep report's own model, published
    by the writer and read by the surface; re-declaring ~20 fields here would create a second place for
    the artifact's shape to drift from itself, and the surface already degrades field by field (a curve
    written before a field simply does not carry it)."""

    available: bool
    sweep: dict[str, Any] | None = None
    #: what was asked for, echoed — so a client can tell "this is the curve you selected" from "this is
    #: the latest one" without re-deriving it from the payload
    pass_id: str | None = None
    dial: str | None = None
    metric_slice: str | None = None
    labels: list[str] = Field(default_factory=list)


class BacktestSweepRefOut(BaseModel):
    """ONE CURVE'S HEADER — what a reader picks by, never its points.

    A store accumulates curves and a switcher that listed them would otherwise parse every point of every
    one. These are the fields a choice is made on (which pass, which dial, which slice, which window,
    what was pre-registered) plus the two that decide whether two curves may be read together AT ALL: the
    clock they were swept on and the mirror they were swept over."""

    pass_id: str
    #: the dial key this curve is addressed by — `"-".join(dial_names)`, or `grid` for a cartesian set
    dial: str
    dial_names: list[str] = Field(default_factory=list)
    #: `key1_source=ratified_catalyst` when the curve was read on one algorithm family, else empty. One
    #: pass may carry the same dial pooled AND sliced; they are two measurements and never resolve to
    #: each other.
    metric_slice: str = ""
    hypothesis: str = ""
    decision_rule: str = ""
    clock: str = "record"
    window_start: str = ""
    window_end: str = ""
    n_windows: int = 0
    n_points: int = 0
    plateau_width: int = 0
    #: which cross-window agreement the band was keyed on — meaningless without it
    plateau_rule: str = "sign_agreement"
    mirror_hash: str = ""
    #: True when the pass swept an EXISTING frozen mirror rather than exporting its own
    mirror_reused: bool = False
    pass_curves: list[str] = Field(default_factory=list)


class BacktestSweepsResponse(BaseModel):
    """Every kept curve, newest pass first. `available: false` when this stack has no store."""

    available: bool
    sweeps: list[BacktestSweepRefOut] = Field(default_factory=list)
    labels: list[str] = Field(default_factory=list)


# --- the login door (auth PR 1b, app/routers/auth.py, docs/AUTH.md) ---


class LoginRequest(BaseModel):
    """Email + password. The email matches case-insensitively."""

    email: EmailIn
    password: PasswordIn


class ChangePasswordRequest(BaseModel):
    """The current password and the new one (at least 12 characters)."""

    current: PasswordIn
    new: PasswordIn


class MeOut(BaseModel):
    """The signed-in caller. `role` is `user` or `super_admin` (the data steward: Admin, Backtest, the
    business-type re-tag). `workspace_id` is the one workspace every user sits on in this release.
    """

    id: UUID
    email: str
    display_name: str
    role: Literal["user", "super_admin"]
    workspace_id: UUID


class MeTokenOut(BaseModel):
    """The bearer a request signed in with: `token` (a personal access token) or `oauth` (an app connected through
    the OAuth sign-in, with its `client_id`). `scopes` are what it may do: `read`, plus `steward` for a super admin's
    token or an app the steward granted it. `resource` is the endpoint an app's token was issued for; a personal
    access token has none."""

    principal: Literal["token", "oauth"]
    client_id: str | None = None
    resource: str | None = None
    scopes: list[str]


class AuthMeOut(MeOut):
    """The signed-in caller. For a bearer, `token` says which kind and its scopes (and an app's `role` is
    `super_admin` only when the user is one AND granted it `steward`); omitted for a browser session.
    `account_role` is the account's own role, before a read-only bearer's cap: a steward's read-only token reads
    `role: user` with `account_role: super_admin`, so a client can tell why the Admin tools are hidden.
    """

    token: MeTokenOut | None = None
    account_role: Literal["user", "super_admin"] | None = None


# --- the Settings page (app/routers/account.py, docs/AUTH.md §Settings page) ---


class ProfileUpdate(BaseModel):
    """My display name and email. The name is trimmed and must not be empty; the email needs an `@` and must not
    be another user's (case-insensitively). `current_password` is required when the email differs from my saved
    one, and ignored otherwise."""

    display_name: Line
    email: EmailIn
    current_password: PasswordIn | None = None


class SlackWebhookOut(BaseModel):
    """Whether I have a Slack webhook set, and when it was last saved. The URL itself is never returned. With a
    webhook set, the newest delivery attempt to it: when (`last_attempt_at`), what (`last_kind`: an armed call,
    the nightly digest or a test message), whether Slack accepted it (`last_delivered`) and a machine-safe
    `last_detail` (`http_<status>`, `timeout`, `connection_failed` or `error`), plus when Slack last accepted one
    (`last_success_at`). All null when nothing has been sent to this webhook yet."""

    set: bool
    updated_at: datetime | None = None
    last_attempt_at: datetime | None = None
    last_kind: Literal["armed_call", "digest", "test"] | None = None
    last_delivered: bool | None = None
    last_detail: str | None = None
    last_success_at: datetime | None = None


class SlackWebhookIn(BaseModel):
    """A Slack incoming-webhook URL: it must start with `https://hooks.slack.com/`."""

    url: UrlText


class SlackTestOut(BaseModel):
    """The test message's outcome: `delivered` when Slack answered 2xx, and a short plain `detail`."""

    delivered: bool
    detail: str


class AgentsOut(BaseModel):
    """How an AI client reaches my workspace on this install. `hosted` is true when the app has a public address
    (the agent tools server answers at `connector_url`); `steward` is whether I am a super admin; `stdio_server`
    is whether the local agent tools server exists (always, on every install); `oauth` is whether an AI client can
    sign in here with my email and password (the OAuth sign-in is mounted)."""

    hosted: bool
    connector_url: str | None = None
    steward: bool
    stdio_server: bool
    oauth: bool = False


class TokenOut(BaseModel):
    """One of my access tokens. The token itself is never returned after it is created. `scopes` is what it may
    do: `read`, plus `steward` for a steward's token, and such a token can only read; null is a full-access token
    (made by the operator's command line), which holds my role's scopes and can change things. `last_used_at` is
    null when it was never used (it is updated at most every 5 minutes); `revoked_at` is set once it is revoked.
    """

    id: UUID
    name: str
    scopes: list[str] | None = None
    created_at: datetime
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None


class TokenListOut(BaseModel):
    """My access tokens: live ones first, then revoked ones, newest first within each."""

    tokens: list[TokenOut]


class TokenCreateIn(BaseModel):
    """A name for a new access token (trimmed, 1 to 60 characters), e.g. the machine or client it is for."""

    name: Line


class TokenCreatedOut(BaseModel):
    """The new access token. `token` is shown in this reply only, never again: store it where the client reads
    it. It can only read: `scopes` are my role's (`read`, plus `steward` for a steward)."""

    id: UUID
    name: str
    scopes: list[str] | None = None
    created_at: datetime
    token: str


# --- the OAuth sign-in (app/routers/oauth_consent.py, app/routers/account.py, docs/CONNECTORS.md) ---


class ConsentScopeOut(BaseModel):
    """One scope an app asked for: `label` is the consent page's words; `grantable` is false when my account cannot
    grant it (the `steward` scope for a plain user), and Allow then leaves it out."""

    name: str
    label: str
    grantable: bool


class ConsentOut(BaseModel):
    """A pending sign-in request from an app. `client_known` is true for a client Alpha Deck ships with (Claude,
    Claude Code) and false for one that registered itself under `client_name`. `redirect_host` is where Allow or
    Deny sends me back. The request expires at `expires_at` (ten minutes after the app asked)."""

    client_name: str
    client_known: bool
    scopes: list[ConsentScopeOut]
    redirect_host: str
    expires_at: datetime


class ConsentDecisionIn(BaseModel):
    decision: Literal["allow", "deny"]


class ConsentDecisionOut(BaseModel):
    """Where to send the browser next: the app's redirect URI with a one-time code (Allow) or `access_denied`
    (Deny)."""

    redirect_to: str


class ConnectionOut(BaseModel):
    """An app connected to my account. `scopes` are what I allowed; `last_used_at` is null when it never read
    anything (updated at most every 5 minutes); `revoked_at` is set once I disconnected it."""

    id: UUID
    client_name: str
    client_known: bool
    scopes: list[str]
    created_at: datetime
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None


class ConnectionListOut(BaseModel):
    """The apps connected to my account: live ones first, then disconnected ones, newest first within each."""

    connections: list[ConnectionOut]


class AdminOAuthClientsOut(BaseModel):
    """How many OAuth clients are registered: the `static` ones Alpha Deck ships with and the `dcr` ones that
    registered themselves."""

    static: int
    dcr: int
