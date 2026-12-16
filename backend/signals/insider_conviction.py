from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta, timezone
from typing import Any, NamedTuple
from uuid import UUID

from domain.config import DEFAULT_CONFIG, CallConfig
from domain.enums import Grade, Kind, Role
from domain.insider_holds import filing_night_clause, held_detail, is_filing_night
from domain.insider_instrument import is_other_security, other_security_label
from domain.insider_internal_transfers import is_internal_transfer, screened_label
from domain.insider_joint_reports import (
    JOINT_ACCESSIONS,
    joint_accessions,
    joint_labels,
    roles_of,
)
from domain.market_time import edgar_night, view_day
from domain.signal import SignalEvent
from domain.splits import tape_scale
from signals.base import Detector, SignalPointInTimeData
from signals.common import entry_signal_is_live, fired_signal, source_provenance
from signals.registry import register_detector

DETECTOR_NAME = "insider_conviction"
# the Form 4 codes this detector reads (open-market OR private purchase), declared on the Detector
# so the amendment classifier's signal code set is DERIVED from it
# (signals.horizons.insider_signal_codes)
TXN_CODES: frozenset[str] = frozenset({"P"})


def _is_senior(role: str | None, keywords: frozenset[str]) -> bool:
    if not role:
        return False
    r = role.lower()
    return any(k in r for k in keywords)


def _score(n_distinct: int, total_usd: float, senior: bool, cfg: CallConfig) -> float:
    # Conservative, bounded: scales with cluster breadth + seniority + size, capped below "certain".
    s = 0.4
    s += min(n_distinct, 3) * 0.1
    s += 0.2 if senior else 0.0
    s += min(total_usd / (cfg.insider_core_min_usd * 4.0), 1.0) * 0.2
    return round(min(s, 0.95), 4)


def _is_open_market_buy(
    txn: dict[str, Any],
    day_lows: dict[date, float],
    cfg: CallConfig,
    price_scale: Callable[[date], float] | None = None,
) -> bool:
    """Does this code-P purchase belong in the open-market conviction total?

    Code P also covers offer-price subscriptions (IPO, PIPE, placement): a buy more than
    ``insider_offmarket_below_low_frac`` below the day's EOD low is excluded, as is a row above
    ``insider_max_plausible_txn_usd``. No day low, or a filing-night row → kept (invariant 9).
    ``price_scale`` puts the as-traded price on the tape's split scale first.
    """
    if float(txn.get("usd") or 0.0) > cfg.insider_max_plausible_txn_usd:
        return False
    if is_filing_night(txn):
        # a held row counted from its FILING NIGHT (domain.insider_holds): the day is not its trade day, so
        # the day-low screen cannot judge it — skipped, the row stays counted
        return True
    price = txn.get("price")
    low = day_lows.get(txn.get("valid_from"))
    if price is not None and low is not None:
        scale = price_scale(txn["valid_from"]) if price_scale is not None else 1.0
        if float(price) * scale < low * (1.0 - cfg.insider_offmarket_below_low_frac):
            return False
    return True


def _is_above_day_high(
    txn: dict[str, Any],
    day_highs: dict[date, float],
    cfg: CallConfig,
    price_scale: Callable[[date], float] | None = None,
) -> bool:
    """Priced above the day's EOD high by more than ``insider_offmarket_above_high_frac``: another
    instrument's placement or a mis-keyed price, not this line's open market. The price goes onto
    the tape's split scale first. No price, no high, or a filing-night row → False, kept (#9).
    """
    price = txn.get("price")
    high = day_highs.get(txn.get("valid_from"))
    if price is None or high is None or is_filing_night(txn):
        return False
    scale = price_scale(txn["valid_from"]) if price_scale is not None else 1.0
    return float(price) * scale > high * (1.0 + cfg.insider_offmarket_above_high_frac)


def _above_high_label(rows: Sequence[dict[str, Any]]) -> str | None:
    """``"1 above-day's-high txn ($16,700,000) set aside"`` for the above-high rows, else ``None`` (#6)."""
    if not rows:
        return None
    usd = sum(float(r.get("usd") or 0.0) for r in rows)
    n = len(rows)
    return f"{n} above-day's-high txn{'s' if n != 1 else ''} (${usd:,.0f}) set aside"


def _norm_entity(name: str | None) -> str:
    """Casefold, collapse whitespace, drop a trailing period. Corporate suffixes are not stripped: a
    self-filing has the same name on both sides, and stripping would risk excluding a real buy (#9).
    """
    if not name:
        return ""
    return " ".join(name.strip().casefold().rstrip(".").split())


def _is_issuer_self(txn: dict[str, Any], issuer_name: str | None) -> bool:
    """Did the issuer file this Form 4 on itself (a buyback, treasury or ADR mechanic)?

    Matched by ``rpt_owner_cik == issuer_cik``, else by the filer name equal to the row's
    ``issuer_name`` or the passed ``issuer_name``. A missing CIK or a name mismatch keeps the row.
    """
    oc, ic = txn.get("rpt_owner_cik"), txn.get("issuer_cik")
    if oc and ic and str(oc).strip().lstrip("0") == str(ic).strip().lstrip("0"):
        return True
    filer = _norm_entity(txn.get("insider_name"))
    issuer = _norm_entity(txn.get("issuer_name") or issuer_name)
    return bool(filer) and filer == issuer


# A title naming a depositary instrument is the US ADR we hold and is KEPT even if it also cites the
# ordinary symbol (recall-safe #9). Both SEC spellings covered.
_ADR_TITLE_TOKENS = ("depositary", "depository")


def _norm_title(s: str | None) -> str:
    """Casefold and collapse whitespace, so the foreign-symbol test ignores case and spacing."""
    if not s:
        return ""
    return " ".join(str(s).casefold().split())


def _is_foreign_ordinary(txn: dict[str, Any]) -> bool:
    """Is this row in the issuer's home-market ordinary line, filed on its US ADR's tape?

    A dual-listed issuer's one Form 4 stream lands every row on the ADR. Screened only when the
    issuer declares ``issuer_foreign_symbol`` and the row's ``security_title`` names it without a
    depositary token. No symbol or no title → kept (invariant 9).
    """
    fsym = txn.get("issuer_foreign_symbol")
    title = _norm_title(txn.get("security_title"))
    if not fsym or not title:
        return False  # not dual-listed / no title -> KEPT (keep-when-ambiguous, #9)
    if any(tok in title for tok in _ADR_TITLE_TOKENS):
        return False  # the title names the US depositary line we hold -> KEPT
    return _norm_title(fsym) in title


class _Candidate(NamedTuple):
    """One qualifying candidate anchor's cluster (see ``score``'s anchor walk).

    ``anchor`` is the cluster's latest trade date; ``public`` is the night its latest filing became
    public (``_public_night``), the cluster's clock.
    """

    is_core: bool
    anchor: date
    buys: list[dict[str, Any]]
    total_usd: float
    n_distinct: int
    senior: bool
    liveness: int
    public: date


# what a buy's provenance says when its row carries no SEC acceptance (its clock is then its trade date)
NO_ACCEPTANCE = "no acceptance stored"


def _acceptance(txn: dict[str, Any]) -> datetime | None:
    """The buy's SEC acceptance (``accepted``) as an aware instant, or ``None``. Never
    ``recorded_at``: a clock on bookkeeping would make the card depend on the ingest (invariant 1).
    A naive value is read as UTC."""
    v = txn.get("accepted")
    if isinstance(v, datetime):
        return v if v.tzinfo is not None else v.replace(tzinfo=timezone.utc)
    return None


def _buy_night(txn: dict[str, Any]) -> date:
    """One buy's clock day: ``edgar_night`` of its acceptance, never before its own trade date. A
    buy with no acceptance keeps its trade date."""
    at = _acceptance(txn)
    trade = txn["valid_from"]
    return trade if at is None else max(trade, edgar_night(at))


def _public_night(buys: Sequence[dict[str, Any]], asof: date) -> date:
    """The insider clock: the latest ``_buy_night`` among the cluster's kept buys, capped at
    ``asof``. Deterministic in the filings alone; no stored time reaches it."""
    return min(max(_buy_night(t) for t in buys), asof)


def _cluster_at(
    p_buys: list[dict[str, Any]], anchor: date, asof: date, w: float, cfg: CallConfig
) -> _Candidate | None:
    """Evaluate the cohesion cluster anchored on ``anchor`` — or None if it does not qualify.

    The window ``[anchor - insider_cluster_window_days, anchor]`` is on trade dates; its upper bound
    keeps a later buy out of an older anchor's total. Liveness counts from ``_public_night``.
    """
    floor = anchor - timedelta(days=cfg.insider_cluster_window_days)
    buys = [t for t in p_buys if floor <= t["valid_from"] <= anchor]
    total_usd = float(
        sum(float(t.get("usd") or 0) * (w if t.get("aff_10b5_1") is True else 1.0) for t in buys)
    )
    if total_usd < cfg.insider_min_usd:
        return None
    distinct = {t.get("insider_name") for t in buys if t.get("insider_name")}
    # every role a row speaks for — a joint-report survivor carries its co-reporters' too, so a buy a senior
    # officer co-reported stays senior when it is counted once (domain.insider_joint_reports)
    senior = any(
        _is_senior(role, cfg.insider_senior_role_keywords) for t in buys for role in roles_of(t)
    )
    # core via a multi-insider cluster, OR a single strong senior buy above the high floor (calibration)
    is_core = senior and (
        (len(distinct) >= cfg.insider_core_min_distinct and total_usd >= cfg.insider_core_min_usd)
        or total_usd >= cfg.insider_strong_single_usd
    )
    liveness = (
        cfg.insider_core_alpha_liveness_days if is_core else cfg.insider_flip_alpha_liveness_days
    )
    # Freshness floor at the GRADED horizon (mirrors volume_breakout): drop the cluster once its edge
    # has decayed for its grade, so re-derivation/replay stays honest and a flip can't linger for months.
    # The window counts from the night the cluster's latest filing was public, not its trade date,
    # so a late filing cannot expire before anyone could read it.
    public = _public_night(buys, asof)
    if not entry_signal_is_live(public, liveness, asof):
        return None
    return _Candidate(is_core, anchor, buys, total_usd, len(distinct), senior, liveness, public)


def _accession_detail(
    buys: Sequence[dict[str, Any]], accessions: set[str]
) -> dict[str, dict[str, Any]]:
    """Each cited filing's work (#6): ``traded``, the trade dates of the cluster's buys it reports;
    ``accepted``, the latest acceptance among buys under its own accession, or ``NO_ACCEPTANCE``
    (absent for a co-reporter's filing). Only filing facts, so every ingest yields the same card."""
    traded: dict[str, set[date]] = {acc: set() for acc in accessions}
    accepted: dict[str, datetime | None] = {}
    for t in buys:
        own = str(t["accession"]) if t.get("accession") else None
        cited = {str(a) for a in t.get(JOINT_ACCESSIONS) or ()}
        if own is not None:
            cited.add(own)
        for acc in cited:
            traded.setdefault(acc, set()).add(t["valid_from"])
        if own is not None:
            at = _acceptance(t)
            prev = accepted.get(own)
            accepted[own] = at if prev is None or (at is not None and at > prev) else prev
    # keys in jsonb's own order (shorter first, then bytewise: "traded" before "accepted"), so a card stored in a
    # jsonb column (calls, edition pages) reads back byte-identical to the engine's
    out: dict[str, dict[str, Any]] = {}
    for acc in accessions:
        d: dict[str, Any] = {"traded": [x.isoformat() for x in sorted(traded.get(acc, ()))]}
        if acc in accepted:
            at = accepted[acc]
            d["accepted"] = NO_ACCEPTANCE if at is None else at.astimezone(timezone.utc).isoformat()
        d.update(held_detail(buys, acc))
        out[acc] = d
    return out


def score(
    txns: list[dict[str, Any]],
    security_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
    day_lows: dict[date, float] | None = None,
    issuer_name: str | None = None,
    price_scale: Callable[[date], float] | None = None,
    day_highs: dict[date, float] | None = None,
) -> SignalEvent | None:
    """Pure: score an open-market insider cluster into a Key-1 SignalEvent (or None).

    Code P only. Screened rows leave the total; those the label names are listed there. A missing
    screen input disables only that screen. Every kept-buy date is a candidate anchor; the strongest
    live cluster fires (core first, then the latest anchor), dated at its ``_public_night``.
    """
    lows = day_lows or {}
    highs = day_highs or {}
    # 10b5-1 planned-buy weight (`insider_10b5_1_buy_weight`): scales a KEPT planned buy's $
    # contribution; w == 0.0 screens the buy out entirely, so the anchor moves. At 1.0 it is an
    # exact identity. Only an explicit `aff_10b5_1 is True` weighs; None/False weigh 1.0 (#9).
    w = cfg.insider_10b5_1_buy_weight
    # an INTERNAL TRANSFER (a buy matched to a sale between linked filers — domain.insider_internal_transfers,
    # tagged in the read) is no purchase at all: kept on the read, left out here, NAMED in the label below (#6)
    transfers = [
        t
        for t in txns
        if t.get("txn_code") in TXN_CODES
        and t.get("valid_from") is not None
        and t["valid_from"] <= asof
        and is_internal_transfer(t)
    ]
    in_scope = [
        t
        for t in txns
        if t.get("txn_code") in TXN_CODES
        and t.get("valid_from") is not None
        and t["valid_from"] <= asof
        and not is_internal_transfer(t)
    ]
    # a trade in a NON-COMMON security of the issuer (by its own title, domain.insider_instrument): kept on the
    # read, left out here, NAMED in the label below (#6)
    other_security = [t for t in in_scope if is_other_security(t)]
    # the rows every earlier screen keeps (unchanged by this rule)
    passed = [
        t
        for t in in_scope
        if not is_other_security(t)
        and _is_open_market_buy(t, lows, cfg, price_scale)
        and not _is_issuer_self(t, issuer_name)
        and not _is_foreign_ordinary(
            t
        )  # a home-market ordinary row filed on the ADR's tape
        and not (w == 0.0 and t.get("aff_10b5_1") is True)
    ]
    # priced above the day's own high by more than the dial: set aside, NAMED in the label below (#6)
    above_high = [t for t in passed if _is_above_day_high(t, highs, cfg, price_scale)]
    p_buys = [t for t in passed if not _is_above_day_high(t, highs, cfg, price_scale)]
    if not p_buys:
        return None
    # THE ANCHOR WALK: every distinct kept-buy date is a candidate anchor, newest -> oldest, each
    # evaluated on its own window so unrelated buys months apart aren't fused into one cluster. A
    # small late buy must not shadow an older, still-live CORE. The event is stamped at the chosen
    # cluster's public night, which anchors exit_by, liveness and event_date. See docs/DETECTORS.md.
    # The walk stops once an anchor (a TRADE date) is older than the LONGEST configured liveness: a
    # trade that old is stale however late its filing, which keeps horizons() exact.
    earliest_live_anchor = asof - timedelta(
        days=max(cfg.insider_core_alpha_liveness_days, cfg.insider_flip_alpha_liveness_days)
    )
    candidates: list[_Candidate] = []
    for candidate_anchor in sorted({t["valid_from"] for t in p_buys}, reverse=True):
        if candidate_anchor < earliest_live_anchor:
            break
        found = _cluster_at(p_buys, candidate_anchor, asof, w, cfg)
        if found is not None:
            candidates.append(found)
    if not candidates:
        return None
    # the strongest LIVE conviction: prefer a CORE cluster, then the most recent anchor — the same
    # selection key catalyst_conviction uses to pick among live catalysts.
    best = max(candidates, key=lambda c: (c.is_core, c.anchor))
    # the cluster's filings — a joint report's co-reporters' filings included (the work shown, #6)
    by_accession = joint_accessions(best.buys)
    detail = _accession_detail(best.buys, by_accession)
    # the trade dates — the cluster's composition — stay on the label now that the fire date is the filing's
    traded = sorted({t["valid_from"] for t in best.buys})
    span = (
        traded[0].isoformat()
        if len(traded) == 1
        else f"{traded[0].isoformat()} to {traded[-1].isoformat()}"
    )
    label = (
        f"{best.n_distinct} insider{'s' if best.n_distinct != 1 else ''}"
        f"{' incl. senior officer' if best.senior else ''} bought "
        f"${best.total_usd:,.0f} open-market (code P) across {len(best.buys)} txns (traded {span})"
    )
    # the internal transfers inside THIS cluster's window, named beside the number (only when present — a card
    # without one keeps its exact label, no record churn)
    floor = best.anchor - timedelta(days=cfg.insider_cluster_window_days)
    screened = screened_label([t for t in transfers if floor <= t["valid_from"] <= best.anchor])
    if screened:
        label += f"; {screened}"
    # the non-common-security and above-high rows inside THIS cluster's window, named only when present (no churn)
    other = other_security_label(
        [t for t in other_security if floor <= t["valid_from"] <= best.anchor]
    )
    if other:
        label += f"; {other}"
    above = _above_high_label([t for t in above_high if floor <= t["valid_from"] <= best.anchor])
    if above:
        label += f"; {above}"
    joint = joint_labels(best.buys)  # trades several persons reported, counted once (named, #6)
    if joint:
        label += f"; counted once: {'; '.join(joint)}"
    placed = filing_night_clause(best.buys)  # held rows dated at their filing night (named, #6)
    if placed:
        label += f"; {placed}"
    return fired_signal(
        detector=DETECTOR_NAME,
        security_id=security_id,
        role=Role.ENTRY_TRIGGER,
        kind=Kind.INSIDER,
        grade=Grade.CORE if best.is_core else Grade.FLIP,
        score=_score(best.n_distinct, best.total_usd, best.senior, cfg),
        label=label,
        alpha_liveness_days=best.liveness,
        provenance=[
            source_provenance("form4", acc, detail=detail[acc]) for acc in sorted(by_accession)
        ],
        asof=best.public,
    )


def detect(
    pit: SignalPointInTimeData,
    security_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> SignalEvent | None:
    """Key 1, insider conviction (warms). Reads Form 4 rows via the point-in-time view, plus the
    day low and high maps, the security's name and its split scale for ``score``'s screens.
    """
    bars = pit.price_history(security_id)
    day_lows = {b["d"]: float(b["low"]) for b in bars if b.get("low") is not None}
    day_highs = {b["d"]: float(b["high"]) for b in bars if b.get("high") is not None}
    return score(
        pit.insider_txns(security_id),
        security_id,
        asof,
        cfg,
        day_lows=day_lows,
        issuer_name=pit.security_name(security_id),
        price_scale=tape_scale(pit.split_events(security_id), through=view_day(pit.known_at)),
        day_highs=day_highs,
    )


def horizons(cfg: CallConfig) -> dict[str, int | None]:
    """The READ-HORIZON declaration (``signals/horizons.py``): the furthest-back event date ``detect``
    can ever need per table, from the SAME dials ``score`` runs with.

    Both tables: ``max(core, flip liveness) + insider_cluster_window_days``, the oldest buy a
    qualifying cluster can hold. The bars feed only the day low and high maps for those buys.
    """
    days = (
        max(cfg.insider_core_alpha_liveness_days, cfg.insider_flip_alpha_liveness_days)
        + cfg.insider_cluster_window_days
    )
    return {"fact_insider_txn": days, "fact_price_eod": days}


DETECTOR = register_detector(
    Detector(name=DETECTOR_NAME, detect=detect, horizons=horizons, txn_codes=TXN_CODES)
)
