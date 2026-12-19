"""The Workbench scoring engine: pure, data-derived, re-derived on read.

``score_member(pit, member, cfg)``: each figure comes from a tenant-filtered as-of read off the
``PointInTimeData``; nothing persists. Every pip cutoff comes from ``CallConfig`` (no hardcoded
thresholds; a test scans for float literals). The dilution meter reuses
``dilution_clock.overhang_pct`` (invariant #8), the catalyst meter ``catalyst_conviction.liveness``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from domain import ads
from domain.burn_pace import stored_pace
from domain.cash_currency import currency_symbol
from domain.config import DEFAULT_CONFIG, CallConfig
from domain.enums import Grade
from domain.platform_values import pick_current, ratifier_kind
from domain.signal import Provenance
from domain.splits import applicable, listed_from_row
from domain.thesis import BasketMember, Thesis
from domain.workbench import ScoredFigure, ScoredMember
from platform_values import words
from signals import catalyst_conviction, dilution_clock
from signals.base import PointInTimeData
from signals.common import entry_signal_is_live
from signals.horizons import derive_bounds

_MONTHS_PER_QUARTER = 3  # quarterly burn -> monthly (a calendar fact, not a calibration dial)

# fit label: purity drives the base read; runway/dilution append a risk flag. Pip-level (not float) rules.
_FIT_BY_PURITY = {
    4: "pure-play",
    3: "core exposure",
    2: "partial exposure",
    1: "peripheral",
    0: "off-thesis",
}
_FIT_FUNDING_RISK_PIP = 1  # runway pips <= this -> "funding risk"
_FIT_DILUTION_RISK_PIP = 3  # dilution pips >= this -> "dilution risk"
# the prefix of the dilution meter's why-no-figure entry: ``dilution:no_data`` | ``none_live`` | ``unmeasured``
DILUTION_READ_REF = "dilution:"


def dilution_read_status(figure: ScoredFigure) -> str | None:
    """The status a dilution figure carries when it has no overhang (``dilution_clock.OverhangStatus``), else
    ``None``."""
    for p in figure.provenance:
        if p.source == "computed" and p.ref.startswith(DILUTION_READ_REF):
            return p.ref[len(DILUTION_READ_REF) :]
    return None


def _bucket(value: float, cutoffs: tuple[float, ...]) -> int:
    """0..len(cutoffs) pips: how many ascending lower-bound cutoffs ``value`` meets or exceeds."""
    return sum(1 for c in cutoffs if value >= c)


def _prov(fact: dict[str, Any], *, own: bool = False, **figures: Any) -> Provenance:
    """Provenance from a scoring fact: its ``source`` (the basis), ``source_ref`` (the filing) and
    ``note``, with the fact's own ``figures`` in ``detail`` so the ratify panel shows what is on
    file. ``set_by`` is a kind, never the stored ``ratified_by``: ``ratifier_kind`` for a shared
    value, ``you`` for the reader's own row a person ratified. Display only, never a scoring input.
    """
    detail: dict[str, Any] = {k: v for k, v in figures.items() if v is not None}
    if fact.get("note"):
        detail["note"] = fact["note"]
    by = fact.get("ratified_by")
    if not own:
        detail["set_by"] = ratifier_kind(by)
    elif ratifier_kind(by) != "machine":
        detail["set_by"] = "you"
    return Provenance(source=fact["source"], ref=fact["source_ref"], detail=detail)


# The READ-HORIZON declaration (``signals/horizons.py``) for the scored PIT: every table the meters read
# is UNBOUNDED (``None``). ``fact_price_eod`` in particular must stay unbounded — ``_market_cap`` prices
# off the LATEST bar as-of, however old it is (a stale/delisted name still shows "price on file"), so an
# event-time floor would flip that reading, not just trim it.
HORIZONS: dict[str, int | None] = {
    "fact_revenue_mix": None,
    "fact_cash_burn": None,
    "fact_catalyst": None,
    "fact_dilution": None,
    "fact_shares_outstanding": None,
    "fact_price_eod": None,
}


def scored_bounds() -> dict[str, int | None]:
    """The SCORED PIT's read bounds (``/workbench/theses/{id}/scored``) — derived from ``HORIZONS``, so
    every bounded table reads ``None`` (unbounded) and the basket prefetch is the whole gain."""
    return derive_bounds([HORIZONS])


def _purity(pit: PointInTimeData, sid, cfg: CallConfig) -> ScoredFigure:
    """Exposure concentration — the largest revenue-line % for the name (the basis rides ``source``)."""
    facts = pit.revenue_mix_facts(sid)
    if not facts:
        return ScoredFigure()  # "—": no purity data
    best = max(facts, key=lambda f: float(f["mix_pct"]))
    pct = float(best["mix_pct"])
    prov = _prov(best, own=True, mix_pct=pct, segment_label=best["segment_label"])
    return ScoredFigure(pips=_bucket(pct, cfg.purity_pip_pct), value=pct, provenance=[prov])


def _runway(pit: PointInTimeData, sid, cfg: CallConfig, *, applies: bool = True) -> ScoredFigure:
    """Months of funding at last quarter's burn (cash / monthly burn); cash-generative reads the top
    pip. The year-to-date pace rides the provenance detail only. ``applies=False``
    (``runway_applies`` said no): no pips and no months, the stored cash and burn kept on the
    provenance without the pace, and a ``runway:not-applicable`` entry."""
    facts = pit.cash_burn_facts(sid)
    if not facts:
        if not applies:
            return _runway_not_applicable([])
        return ScoredFigure()  # "—": no cash/burn data
    best = pick_current(facts)  # THE one pick (domain.platform_values, D1 a)
    cash, burn = float(best["cash_usd"]), float(best["quarterly_burn_usd"])
    # the figures' own currency: the caveat sentence speaks it; the detail carries the stored code
    # and the investment split so every screen labels the cash (``domain.cash_currency``; the front
    # end's twin)
    pace = (
        stored_pace(best, symbol=currency_symbol(best.get("currency"), source=best.get("source")))
        if applies
        else None
    )
    part = best.get("investments_usd")
    prov = _prov(
        best,
        cash_usd=cash,
        quarterly_burn_usd=burn,
        currency=best.get("currency"),  # None = not recorded: _prov drops it
        investments_usd=None if part is None else float(part),
        ytd_quarterly_burn_usd=None if pace is None else pace.ytd_quarterly_burn_usd,
        ytd_burn_days=None if pace is None else pace.ytd_days,
        ytd_runway_months=None if pace is None else pace.ytd_runway_months,
        pace_caveat=None if pace is None else pace.caveat,
    )
    if not applies:
        return _runway_not_applicable([prov])
    if burn <= 0:  # cash-generative: no burn-funding risk -> the top pip, no finite months figure
        return ScoredFigure(pips=len(cfg.runway_pip_months), value=None, provenance=[prov])
    months = cash / (burn / _MONTHS_PER_QUARTER)
    return ScoredFigure(
        pips=_bucket(months, cfg.runway_pip_months),
        value=round(months, 1),
        provenance=[prov],
    )


def _runway_not_applicable(facts: list[Provenance]) -> ScoredFigure:
    """The runway of a company it means nothing for: no pips, no value (so ``_fit`` adds no "funding risk"), the
    cash fact's provenance when one is on file, then the ``runway:not-applicable`` entry with the sentence (the
    ``market-cap:awaiting-price`` shape)."""
    na = Provenance(
        source="computed",
        ref="runway:not-applicable",
        detail={"note": words.RUNWAY_NOT_APPLICABLE},
    )
    return ScoredFigure(pips=None, value=None, provenance=[*facts, na])


def _catalysts(pit: PointInTimeData, sid, cfg: CallConfig) -> ScoredFigure:
    """Density of LIVE catalysts (the back half's liveness window). Count + the core-vs-flip grade: 0 live
    -> 0; 1 live core -> 2, 1 live flip -> 1; >= multi -> 3; >= dense -> 4. (0 is a real reading, not "—".)
    """
    facts = pit.catalyst_facts(sid)
    live = [
        f
        for f in facts
        if entry_signal_is_live(f["valid_from"], catalyst_conviction.liveness(f, cfg), pit.asof)
    ]
    n = len(live)
    if n == 0:
        pips = 0
    elif n >= cfg.catalyst_pip_dense_count:
        pips = 4
    elif n >= cfg.catalyst_pip_multi_count:
        pips = 3
    else:  # exactly one live catalyst — graded
        pips = 2 if any(Grade(f["grade"]) is Grade.CORE for f in live) else 1
    prov = [Provenance(source=f["source"], ref=f["source_ref"]) for f in live]
    return ScoredFigure(pips=pips, value=float(n), provenance=prov)


def _dilution(pit: PointInTimeData, sid, cfg: CallConfig) -> ScoredFigure:
    """Convert-overhang PRESSURE — reuses the back half's dilution clock. The raw overhang from
    ``overhang_read`` (one source of overhang); the 4-pip bar reuses ``dilution_overhang_severe_pct``. With
    no figure, no pips and one ``dilution:<status>`` entry carrying why (no fake zero).
    """
    facts = pit.dilution_facts(sid)
    read = dilution_clock.overhang_read(facts, pit.asof)
    pct = read.pct
    if pct is None:
        why = Provenance(
            source="computed",
            ref=f"{DILUTION_READ_REF}{read.status}",
            detail={"note": words.DILUTION_READ_WORDS[read.status]},
        )
        return ScoredFigure(provenance=[why])
    cutoffs = (*cfg.dilution_pip_pct, cfg.dilution_overhang_severe_pct)
    sig = dilution_clock.score(facts, sid, pit.asof, cfg)  # reuse for the rich convert provenance
    prov = list(sig.provenance) if sig is not None else []
    return ScoredFigure(pips=_bucket(pct, cutoffs), value=round(pct, 1), provenance=prov)


def _shares_prov(sh: dict[str, Any]) -> Provenance:
    """The shares fact's provenance entry, ADS-ratio metadata riding along WHEN PRESENT (spec §10):
    ``_prov`` drops None figures, so a legacy / domestic NULL-NULL row renders byte-identically to the
    pre-ratio shape — the regression guarantee the NULL encoding exists for."""
    return _prov(
        sh,
        shares=float(sh["shares"]),
        shares_asof=sh["valid_from"].isoformat(),
        ads_ratio=ads.ratio_float(sh),
        ads_ratio_status=sh.get("ads_ratio_status"),
        ads_ratio_changes_on=(
            sh["ads_ratio_changes_on"].isoformat() if sh.get("ads_ratio_changes_on") else None
        ),
    )


# the provenance ref of a withheld cap, by ``domain.ads.AdsDivisor.kind`` (unread keeps its old ref)
_WITHHELD_REF = {
    "unread": "market-cap:ads-ratio-unread",
    "change_unlisted": "market-cap:ads-ratio-change-unlisted",
    "before_termination": "market-cap:ads-terminated",
    "split_after_termination": "market-cap:ads-terminated",
    "unknown_status": "market-cap:ads-ratio-unread",
    "ratio_stale": "market-cap:ads-ratio-stale",  # 0229: a listed split after the ratio's filing day
}


# the provenance ref of a cap blanked because the steward withheld the share count (``platform_values.stale``)
WITHHELD_SHARES_REF = "market-cap:share-count-withheld"
# the provenance ref of a cap held back because data flags reach the company's price readings
PRICE_FLAGGED_REF = "market-cap:price-flagged"
# the provenance ref of a cap whose share count or close is not positive
NOT_POSITIVE_REF = "market-cap:not-positive"
# the ``detail`` key a cap's why-no-figure entry carries: the owner's ``platform_values.market_cap.Gap``
CAP_GAP_KEY = "gap"


def market_cap_gap(figure: ScoredFigure) -> tuple[str, str | None] | None:
    """``(gap, note)`` from a market-cap figure's why-no-figure entry (``platform_values.market_cap.Gap`` and its
    plain words), or ``None`` when the cap is stated."""
    for p in figure.provenance:
        gap = p.detail.get(CAP_GAP_KEY)
        if isinstance(gap, str):
            note = p.detail.get("note")
            return gap, note if isinstance(note, str) else None
    return None


def _cap_why(
    ref: str, gap: str, note: str, *, source: str = "computed", **detail: Any
) -> Provenance:
    return Provenance(source=source, ref=ref, detail={**detail, "note": note, CAP_GAP_KEY: gap})


def _market_cap(
    pit: PointInTimeData,
    sid,
    withhold: Mapping[str, Any] | None = None,
    flag: str | None = None,
) -> ScoredFigure:
    """A figure, not a meter: the owner's cap (``platform_values.market_cap.cap_of``) read into provenance. A blank
    cap's last entry carries the owner's ``Gap`` under ``CAP_GAP_KEY`` with its words. ``flag`` (the price data
    flags' reason) withholds the cap on screen but keeps ``value``: the Cockpit sort and the Inbox sub-tier read it.
    """
    from platform_values.market_cap import cap_of, cap_words, workbench_shares

    shares_facts = pit.shares_outstanding_facts(sid)
    prices = [b for b in pit.price_history(sid) if b.get("close") is not None]
    latest = prices[-1] if prices else None
    price_prov = (
        Provenance(
            source="price", ref=f"price:{latest['d']}", detail={"close": float(latest["close"])}
        )
        if latest is not None
        else None
    )
    sh = (
        pick_current(shares_facts) if shares_facts else None
    )  # THE one pick (domain.platform_values)
    shares, withheld = workbench_shares(shares_facts, withhold)
    listed = [listed_from_row(r) for r in pit.split_events(sid)] if sh and latest else []
    cell = cap_of(
        shares_withheld=withheld,
        close=(latest["d"], float(latest["close"])) if latest is not None else None,
        shares=shares,
        splits=listed,
    )
    if flag is not None and (sh is not None or latest is not None):
        # the owner's first rule: flagged price readings withhold the cap, whatever else is on file
        inputs = [p for p in (_shares_prov(sh) if sh is not None else None, price_prov) if p]
        flagged = _cap_why(PRICE_FLAGGED_REF, "flagged", cap_words("flagged", flag))
        return ScoredFigure(value=cell.value, provenance=[*inputs, flagged])
    if cell.gap == "withheld":
        held = _cap_why(WITHHELD_SHARES_REF, "withheld", cap_words("withheld", None))
        return ScoredFigure(provenance=[p for p in (price_prov, held) if p is not None])
    if sh is None and latest is None:
        return ScoredFigure()  # "—": nothing on file
    if cell.gap == "no_price":
        assert sh is not None
        awaiting = _cap_why("market-cap:awaiting-price", "no_price", cap_words("no_price", None))
        return ScoredFigure(provenance=[_shares_prov(sh), awaiting])
    assert latest is not None and price_prov is not None
    if cell.gap == "no_shares":
        awaiting = _cap_why(
            f"price:{latest['d']}",
            "no_shares",
            cap_words("no_shares", None),
            source="price",
            close=float(latest["close"]),
        )
        return ScoredFigure(provenance=[awaiting])
    assert sh is not None
    on_file = [_shares_prov(sh), price_prov]
    if cell.gap == "ads_unread":
        # the kind names the provenance ref; the rule itself ran inside ``cap_of``
        kind = ads.ads_divisor(sh, listed, latest["d"]).kind
        why = _cap_why(
            _WITHHELD_REF.get(kind or "", "market-cap:ads-ratio-unread"),
            "ads_unread",
            cap_words("ads_unread", cell.note),
        )
        return ScoredFigure(provenance=[*on_file, why])
    if cell.gap == "basis_unsettled":
        why = _cap_why(
            "market-cap:count-basis-unsettled",
            "basis_unsettled",
            cap_words("basis_unsettled", cell.note),
        )
        return ScoredFigure(provenance=[*on_file, why])
    if cell.gap is not None or cell.value is None:
        gap = cell.gap or "no_cap"
        why = _cap_why(NOT_POSITIVE_REF, gap, cap_words(gap, cell.note))
        return ScoredFigure(provenance=[*on_file, why])
    provenance = on_file
    if cell.split_factor is not None:
        # a split between the share count and the close: the count was put on the close's scale; name the splits
        scale = ads.count_scale(sh, listed, latest["d"])
        basis = scale.basis or sh["valid_from"]
        splits = [
            s for s in applicable(listed, on=latest["d"]) if basis < s.effective_date <= latest["d"]
        ]
        provenance.append(
            Provenance(
                source="computed",
                ref="market-cap:split-adjusted-shares",
                detail={
                    "share_factor": cell.split_factor,
                    "note": (
                        f"The share count is from {basis.isoformat()}, before the "
                        if basis == sh["valid_from"]
                        else f"The share count is stated on the share basis of {basis.isoformat()}, "
                        "before the "
                    )
                    + "; ".join(
                        f"{s.label} (first session {s.effective_date.isoformat()})" for s in splits
                    )
                    + f" — counted x{cell.split_factor:.6g} to match the post-split close.",
                },
            )
        )
    return ScoredFigure(pips=None, value=cell.value, provenance=provenance)


def _fit(purity_pips: int | None, runway_pips: int | None, dilution_pips: int | None) -> str:
    """A deterministic label from the pips (not prose): purity drives the base read; runway and
    dilution append a risk flag."""
    base = "unrated" if purity_pips is None else _FIT_BY_PURITY[purity_pips]
    mods = []
    if runway_pips is not None and runway_pips <= _FIT_FUNDING_RISK_PIP:
        mods.append("funding risk")
    if dilution_pips is not None and dilution_pips >= _FIT_DILUTION_RISK_PIP:
        mods.append("dilution risk")
    return base + (" · " + " · ".join(mods) if mods else "")


def score_member(
    pit: PointInTimeData,
    member: BasketMember,
    cfg: CallConfig = DEFAULT_CONFIG,
    *,
    runway_applies: bool = True,
    withhold: Mapping[str, Any] | None = None,
    price_flag: str | None = None,
) -> ScoredMember:
    """Score one basket member from the point-in-time facts; the member must have a ``security_id``.
    ``runway_applies`` is the runway rule's answer for it (default: applies); ``withhold`` is its
    standing withhold row (None on a history view) and ``price_flag`` why its price readings are flagged, both
    used by the market cap only."""
    sid = member.security_id
    purity = _purity(pit, sid, cfg)
    runway = _runway(pit, sid, cfg, applies=runway_applies)
    catalysts = _catalysts(pit, sid, cfg)
    dilution = _dilution(pit, sid, cfg)
    market_cap = _market_cap(pit, sid, withhold, price_flag)
    # (V2 W5d, the plan's Q8) no "unconfirmed estimates" count: a blank runway or cap is a SHARED value's state
    # (awaiting the steward, no value yet), read with its words from ``GET /platform-values/...``, never a task
    # the user confirms; a blank purity is the user's own to set.
    return ScoredMember(
        security_id=sid,
        segment=member.segment,
        purity=purity,
        runway=runway,
        catalysts=catalysts,
        dilution=dilution,
        market_cap=market_cap,
        fit=_fit(purity.pips, runway.pips, dilution.pips),
    )


def score_thesis(
    pit: PointInTimeData,
    thesis: Thesis,
    cfg: CallConfig = DEFAULT_CONFIG,
    *,
    runway_na: frozenset[UUID] = frozenset(),
    withhold: Mapping[UUID, Mapping[str, Any]] | None = None,
    price_flags: Mapping[UUID, str] | None = None,
) -> list[ScoredMember]:
    """Score every basket member that has a resolved security (re-derived on read; nothing persisted).
    ``runway_na`` = the ids the runway rule says a runway means nothing for (V2 C1; the caller reads the master).
    ``withhold`` = the standing withhold rows by id (``platform_values.stale.withhold_rows``; empty on a history
    view). ``price_flags`` = why each company's price readings are flagged, by id (``platform_values.market_cap.price_flag_reasons``).
    """
    held = withhold or {}
    flags = price_flags or {}
    return [
        score_member(
            pit,
            m,
            cfg,
            runway_applies=m.security_id not in runway_na,
            withhold=held.get(m.security_id),
            price_flag=flags.get(m.security_id),
        )
        for m in thesis.basket
        if m.security_id is not None
    ]
