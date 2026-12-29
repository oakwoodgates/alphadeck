"""Insider-selling cluster risk: the risk-side mirror of ``insider_conviction``.

A risk signal, never an entry trigger: clustered discretionary code-S sales feed the counter-case
and a setup-strength haircut. The score is capped at ``insider_sell_max_score``, below
``risk_block_severity``, so a sell cluster never withholds an arm. Only rows ``_screen`` keeps
cluster. Freshness is enforced here, since the
assembler never ages risks. ``detect`` is gated by ``insider_sell_enabled``; ``score`` is not. The
identity and foreign-line helpers duplicate the buy side's; re-sync them by hand.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from typing import Any
from uuid import UUID

from domain.config import DEFAULT_CONFIG, CallConfig
from domain.enums import Kind, Role
from domain.insider_holds import filing_night_clause, held_detail, is_filing_night
from domain.insider_instrument import OTHER_SECURITY, is_other_security, other_security_label
from domain.insider_internal_transfers import is_internal_transfer, screened_label
from domain.insider_joint_reports import JOINT_REPORTERS, joint_accessions, joint_labels, roles_of
from domain.market_time import view_day
from domain.signal import SignalEvent
from domain.splits import tape_scale
from signals.base import Detector, SignalPointInTimeData
from signals.common import entry_signal_is_live, fired_signal, source_provenance
from signals.registry import register_detector

DETECTOR_NAME = "insider_sell"
# the Form 4 codes this detector reads (open-market sales) — declared on the Detector so the
# amendment classifier's signal code set is DERIVED from it (signals.horizons.insider_signal_codes)
TXN_CODES: frozenset[str] = frozenset({"S"})

# The screen buckets a code-S row can land in (exactly one each — deterministic attribution). Only
# KEPT rows form the cluster; the others are counted and named (label / provenance detail), never
# silently dropped (#6/#9).
_KEPT = "kept"
_PLANNED = "planned"  # aff_10b5_1 is True — a pre-planned 10b5-1 sale (near-noise)
_SELF = "self"  # the issuer filing on itself — never personal insider supply
_BELOW_LOW = "below_low"  # below the day's tape — a discounted secondary, a different risk family
_IMPLAUSIBLE = "implausible"  # physically-impossible $ — bad source data (#3)
_FOREIGN = "foreign"  # a home-market ordinary line filed on the ADR's tape — the wrong instrument
# a sale of a NON-COMMON security of the issuer (preferred, notes, warrants, rights) by its own title
# (domain.insider_instrument) — not supply of the common line. Its wire value is the bucket verbatim.
_OTHER = OTHER_SECURITY
# a sale matched to a buy between LINKED filers (domain.insider_internal_transfers, tagged in the read) — an
# internal transfer, never insider supply. Its wire value is the bucket verbatim.
_TRANSFER = "internal_transfer"

# The COMPLETE vocabulary ``_screen`` can return — the single source of truth for the sell-screen
# buckets, co-located with the constants so a dev ADDING a bucket updates it right HERE (beside the
# constant and the ``return`` branch). The drift-pin test (``tests/scoreboard/test_overlays.py``)
# iterates this set through ``scoreboard.overlays.sell_character_wire`` and asserts every value lands
# in ``InsiderSellOut.character``'s Literal — so a new bucket added WITHOUT its wire-map entry + Literal
# value fails THAT test loudly, never as a runtime response-validation 500 on ``/scoreboard/price-window``.
SELL_SCREEN_BUCKETS: frozenset[str] = frozenset(
    {_KEPT, _PLANNED, _SELF, _BELOW_LOW, _IMPLAUSIBLE, _FOREIGN, _OTHER, _TRANSFER}
)


def _is_senior(role: str | None, keywords: frozenset[str]) -> bool:
    # duplicated from insider_conviction._is_senior (see module docstring) — ONE definition of
    # "senior" in substance: both read cfg.insider_senior_role_keywords.
    if not role:
        return False
    r = role.lower()
    return any(k in r for k in keywords)


def _norm_entity(name: str | None) -> str:
    # duplicated from insider_conviction._norm_entity (see module docstring): casefold + collapse
    # whitespace + drop a trailing period; deliberately no corporate-suffix stripping (a self-filing
    # has the SAME name on both sides; stripping would widen the match and risk excluding a real,
    # non-self sale — recall-safe, #9).
    if not name:
        return ""
    return " ".join(name.strip().casefold().rstrip(".").split())


def _is_issuer_self(txn: dict[str, Any], issuer_name: str | None) -> bool:
    # duplicated from insider_conviction._is_issuer_self (see module docstring): CIK equality first;
    # the name fallback covers rows without the CIK. A missing CIK / name mismatch KEEPS the row.
    oc, ic = txn.get("rpt_owner_cik"), txn.get("issuer_cik")
    if oc and ic and str(oc).strip().lstrip("0") == str(ic).strip().lstrip("0"):
        return True
    filer = _norm_entity(txn.get("insider_name"))
    issuer = _norm_entity(txn.get("issuer_name") or issuer_name)
    return bool(filer) and filer == issuer


# duplicated from insider_conviction (see module docstring — the buy/sell duplicate-with-pointer pattern):
# the ADR/dual-listed screen. Re-sync by hand if the buy side's rule changes.
_ADR_TITLE_TOKENS = ("depositary", "depository")


def _norm_title(s: str | None) -> str:
    # duplicated from insider_conviction._norm_title: casefold + collapse whitespace.
    if not s:
        return ""
    return " ".join(str(s).casefold().split())


def _is_foreign_ordinary(txn: dict[str, Any]) -> bool:
    """Duplicated from ``insider_conviction._is_foreign_ordinary``: is this sale in the issuer's
    home-market ordinary line, filed on its US ADR's tape? A depositary title, no declared symbol or
    no title is kept (#9).
    """
    fsym = txn.get("issuer_foreign_symbol")
    title = _norm_title(txn.get("security_title"))
    if not fsym or not title:
        return False
    if any(tok in title for tok in _ADR_TITLE_TOKENS):
        return False
    return _norm_title(fsym) in title


def _screen(
    txn: dict[str, Any],
    day_lows: dict[date, float],
    issuer_name: str | None,
    cfg: CallConfig,
    price_scale: Callable[[date], float] | None = None,
) -> str:
    """The one bucket of this code-S row, by the first screen it trips: data, instrument, identity,
    linked-filer transfer, price, then the plan flag. No day low or a filing-night row skips the
    price screen. Over-screening sales reads more bullish, so every set-aside is named (#6).
    """
    if float(txn.get("usd") or 0.0) > cfg.insider_max_plausible_txn_usd:
        return _IMPLAUSIBLE
    if _is_foreign_ordinary(txn):  # a home-market ordinary sale filed on the ADR's tape
        return _FOREIGN
    if is_other_security(txn):  # preferred / notes / warrants / rights by the row's own title
        return _OTHER
    if _is_issuer_self(txn, issuer_name):
        return _SELF
    if is_internal_transfer(
        txn
    ):  # a sale to a linked filer (the read's tag) — no insider supply at all
        return _TRANSFER
    price = txn.get("price")
    low = day_lows.get(txn.get("valid_from"))
    # a held row counted from its FILING NIGHT (domain.insider_holds) sits on a day that is not its trade day:
    # the below-low screen cannot judge it and is skipped
    if price is not None and low is not None and not is_filing_night(txn):
        scale = price_scale(txn["valid_from"]) if price_scale is not None else 1.0
        if float(price) * scale < low * (1.0 - cfg.insider_offmarket_below_low_frac):
            return _BELOW_LOW
    if txn.get("aff_10b5_1") is True:  # only an EXPLICIT True screens; None (unknown) is kept
        return _PLANNED
    return _KEPT


def _score(n_distinct: int, total_usd: float, senior: bool, cfg: CallConfig) -> float:
    # Conservative, bounded — the buy-side _score idiom with the RISK CEILING as the clamp: a base
    # plus breadth (distinct sellers), a seniority bump, and dollar-total scaling, clamped to
    # insider_sell_max_score (< risk_block_severity: a sell cluster haircuts setup strength and
    # feeds the counter-case; it can never withhold an arm). The uncapped
    # sum tops out above the ceiling on purpose, so the clamp genuinely BINDS under an extreme
    # cluster (the ceiling test proves it) and lifting the ceiling later is a visible config diff.
    s = 0.25
    s += min(n_distinct, 4) * 0.05
    s += 0.10 if senior else 0.0
    s += min(total_usd / (cfg.insider_sell_min_usd * 8.0), 1.0) * 0.15
    return round(min(s, cfg.insider_sell_max_score), 4)


def score(
    txns: list[dict[str, Any]],
    security_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
    day_lows: dict[date, float] | None = None,
    issuer_name: str | None = None,
    price_scale: Callable[[date], float] | None = None,
) -> SignalEvent | None:
    """Pure: score a clustered discretionary open-market sell episode into a RISK SignalEvent (or None).

    Code S only. Every kept-sale date is a candidate anchor, walked newest to oldest; the first that
    is fresh and clears the $, distinct-seller and senior floors fires, dated at its anchor.
    Screened counts are framed on that episode's window. Ungated by ``insider_sell_enabled``.
    """
    lows = day_lows or {}
    rows = [
        t
        for t in txns
        if t.get("txn_code") in TXN_CODES
        and t.get("valid_from") is not None
        and t["valid_from"] <= asof
    ]
    if not rows:
        return None
    buckets: dict[str, list[dict[str, Any]]] = {b: [] for b in SELL_SCREEN_BUCKETS}
    for t in rows:
        buckets[_screen(t, lows, issuer_name, cfg, price_scale)].append(t)
    kept = buckets[_KEPT]
    if not kept:
        return None

    # THE ANCHOR WALK (see the docstring): each distinct kept-sale date is a candidate FIRE date,
    # newest -> oldest; the first one whose episode clears freshness AND every floor fires. Walking
    # (rather than pinning the single most-recent sale) is what stops a lone late sale from
    # re-anchoring onto itself and silencing a still-live multi-seller cluster.
    anchor: date | None = None
    cluster: list[dict[str, Any]] = []
    total_usd = 0.0
    distinct: set[str | None] = set()
    senior = False
    for candidate_anchor in sorted({t["valid_from"] for t in kept}, reverse=True):
        # Freshness floor on the anchor, detector-enforced (the assembler never ages risks). It is
        # grade-INDEPENDENT here, so once a candidate is stale every OLDER one is too — stop.
        if not entry_signal_is_live(candidate_anchor, cfg.insider_sell_liveness_days, asof):
            break
        lo = candidate_anchor - timedelta(days=cfg.insider_sell_cluster_window_days)
        c = [t for t in kept if lo <= t["valid_from"] <= candidate_anchor]
        c_usd = float(sum(float(t.get("usd") or 0) for t in c))
        if c_usd < cfg.insider_sell_min_usd:
            continue  # quiet: sales under the dollar floor; an older sale date may still anchor
        c_distinct = {t.get("insider_name") for t in c if t.get("insider_name")}
        # "clustered" is the load-bearing word — one big sale is the many-reasons case
        if len(c_distinct) < cfg.insider_sell_min_distinct:
            continue  # quiet: one seller is not a cluster; an older sale date may still anchor one
        # every role a row speaks for — a joint-report survivor carries its co-reporters' too, so a sale a
        # senior officer co-reported stays senior when it is counted once (domain.insider_joint_reports)
        c_senior = any(
            _is_senior(role, cfg.insider_senior_role_keywords) for t in c for role in roles_of(t)
        )
        if cfg.insider_sell_require_senior and not c_senior:
            continue  # quiet: the dial asks for a senior seller and this cluster has none
        anchor, cluster, total_usd, distinct, senior = (
            candidate_anchor,
            c,
            c_usd,
            c_distinct,
            c_senior,
        )
        break  # the most recent qualifying episode — no grade axis on a risk to prefer over recency
    if anchor is None:
        return None
    floor = anchor - timedelta(days=cfg.insider_sell_cluster_window_days)

    def _in_window(t: dict[str, Any]) -> bool:
        return floor <= t["valid_from"] <= anchor

    # the named screens, framed on the SAME episode window — the work shown beside the number (#6)
    planned_w = [t for t in buckets[_PLANNED] if _in_window(t)]
    planned_usd = float(sum(float(t.get("usd") or 0) for t in planned_w))
    below_low_w = [t for t in buckets[_BELOW_LOW] if _in_window(t)]
    self_w = [t for t in buckets[_SELF] if _in_window(t)]
    implausible_w = [t for t in buckets[_IMPLAUSIBLE] if _in_window(t)]
    foreign_w = [t for t in buckets[_FOREIGN] if _in_window(t)]
    transfer_w = [t for t in buckets[_TRANSFER] if _in_window(t)]
    other_w = [t for t in buckets[_OTHER] if _in_window(t)]
    unknown_plan = [t for t in cluster if t.get("aff_10b5_1") is None]

    label = (
        f"{len(distinct)} insider{'s' if len(distinct) != 1 else ''}"
        f"{' incl. senior officer' if senior else ''} sold "
        f"${total_usd:,.0f} open-market (code S) across {len(cluster)} txns"
    )
    if planned_w:
        label += (
            f"; {len(planned_w)} planned-sale (10b5-1) txn{'s' if len(planned_w) != 1 else ''} "
            f"(${planned_usd:,.0f}) screened"
        )
    if below_low_w:
        label += (
            f"; {len(below_low_w)} below-day-low txn{'s' if len(below_low_w) != 1 else ''} "
            f"set aside (not open-market)"
        )
    transfers = screened_label(transfer_w)  # sales to a linked filer, set aside (named, #6)
    if transfers:
        label += f"; {transfers}"
    other = other_security_label(
        other_w
    )  # non-common securities, screened (named, #6; only when present)
    if other:
        label += f"; {other}"
    joint = joint_labels(cluster)  # trades several persons reported, counted once (named, #6)
    if joint:
        label += f"; counted once: {'; '.join(joint)}"
    placed = filing_night_clause(cluster)  # held rows dated at their filing night (named, #6)
    if placed:
        label += f"; {placed}"

    # the work behind the number, stamped on every accession ref (the dilution shared-detail idiom)
    detail = {
        "total_usd": round(total_usd, 2),
        "distinct_sellers": len(distinct),
        "txn_count": len(cluster),
        "senior_in_cluster": senior,
        "anchor": anchor.isoformat(),
        "cluster_window_days": cfg.insider_sell_cluster_window_days,
        "planned_screened": len(planned_w),
        "planned_screened_usd": round(planned_usd, 2),
        "unknown_plan_kept": len(unknown_plan),
        "self_filings_screened": len(self_w),
        "below_low_set_aside": len(below_low_w),
        "implausible_dropped": len(implausible_w),
        "foreign_ordinary_screened": len(foreign_w),  # wrong-instrument rows off the ADR tape
    }
    if joint:  # only when present — a card without a joint report keeps its exact detail (no churn)
        detail["joint_reports_counted_once"] = sum(1 for t in cluster if t.get(JOINT_REPORTERS))
        detail["joint_reporters"] = joint
    if other_w:  # only when present — a card without one keeps its exact detail (no churn)
        detail["other_security_screened"] = len(other_w)
        detail["other_security_screened_usd"] = round(
            float(sum(float(t.get("usd") or 0) for t in other_w)), 2
        )
    if transfer_w:  # likewise only when present — a card without a transfer keeps its exact detail
        detail["internal_transfer_screened"] = len(transfer_w)
        detail["internal_transfer_screened_usd"] = round(
            float(sum(float(t.get("usd") or 0) for t in transfer_w)), 2
        )
    # the cluster's filings — a joint report's co-reporters' filings included (the work shown, #6)
    by_accession = joint_accessions(cluster)
    return fired_signal(
        detector=DETECTOR_NAME,
        security_id=security_id,
        role=Role.RISK_SIGNAL,
        kind=Kind.INSIDER_SELL,
        grade=None,  # a risk is ungraded; and no dearm_grade — this is not a de-arm
        score=_score(len(distinct), total_usd, senior, cfg),
        label=label,
        alpha_liveness_days=None,  # matching dilution/breakdown: freshness is enforced ABOVE
        # a filing with a held row also names how that row is dated (only then — no churn otherwise)
        provenance=[
            source_provenance("form4", acc, detail={**detail, **held_detail(cluster, acc)})
            for acc in sorted(by_accession)
        ],
        asof=anchor,
    )


def detect(
    pit: SignalPointInTimeData,
    security_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> SignalEvent | None:
    """Risk signal, clustered insider selling: Form 4 rows plus the day-low map, the security's name
    and its split scale for ``score``'s screens. Returns ``None`` when ``insider_sell_enabled`` is
    off; registered either way."""
    if not cfg.insider_sell_enabled:
        return None
    day_lows = {
        b["d"]: float(b["low"]) for b in pit.price_history(security_id) if b.get("low") is not None
    }
    return score(
        pit.insider_txns(security_id),
        security_id,
        asof,
        cfg,
        day_lows=day_lows,
        issuer_name=pit.security_name(security_id),
        price_scale=tape_scale(pit.split_events(security_id), through=view_day(pit.known_at)),
    )


def horizons(cfg: CallConfig) -> dict[str, int | None]:
    """The READ-HORIZON declaration (``signals/horizons.py``), from the SAME dials ``score`` runs with.

    Both tables: ``insider_sell_liveness_days + insider_sell_cluster_window_days``, the oldest row
    an episode can hold. The bars feed only the below-day-low screen.
    """
    days = cfg.insider_sell_liveness_days + cfg.insider_sell_cluster_window_days
    return {"fact_insider_txn": days, "fact_price_eod": days}


DETECTOR = register_detector(
    Detector(name=DETECTOR_NAME, detect=detect, horizons=horizons, txn_codes=TXN_CODES)
)
