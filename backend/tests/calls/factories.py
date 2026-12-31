from __future__ import annotations

import uuid
from datetime import date, timedelta

from domain.config import DEFAULT_CONFIG
from domain.enums import CatalystType, FlipReason, Grade, Kind, Role
from domain.signal import Provenance, SignalEvent
from domain.thesis import BasketMember, Catalyst, Evidence, KillCriterion, Thesis

ASOF = date(2026, 6, 2)
SID = uuid.UUID(int=0x1111)


def make_thesis(**overrides) -> Thesis:
    data = dict(
        id=uuid.UUID(int=0x2222),
        name="Psychedelic Therapy",
        narrative="Bullish psychedelic therapy for a decade; the regulatory regime is finally shifting.",
        ticker="DEVCO",
        basket=[
            BasketMember(
                ticker="DEVCO",
                role="Lead developer (launch-ready)",
                security_id=SID,
            )
        ],
        evidence=[
            Evidence(
                id=uuid.UUID(int=0xE1),
                kind="FORM 4",
                label="Cluster of open-market insider buys",
                ref="0001234567-26-000123",
                date_label="2 wks",
            )
        ],
        catalysts=[
            Catalyst(
                id=uuid.UUID(int=0xC1),
                label="Group earnings — revenue ramp vs guidance",
                kind="earnings",
                when_date=date(2026, 6, 11),
                when_label="~9d",
            ),
            Catalyst(
                id=uuid.UUID(int=0xC2),
                label="Launch-readiness milestone",
                kind="clinical",
                when_date=date(2026, 9, 1),
                when_label="~Q3",
            ),
        ],
        kill_criteria=[
            KillCriterion(
                id=uuid.UUID(int=0xC3), text="EO momentum fades without FDA follow-through"
            ),
            KillCriterion(
                id=uuid.UUID(int=0xC4), text="Lead developer dilutes ahead of the catalyst"
            ),
        ],
    )
    data.update(overrides)
    return Thesis(**data)


def insider_event(
    grade: Grade = Grade.CORE,
    score: float = 0.82,
    fired: bool = True,
    liveness: int | None = None,
    security_id: uuid.UUID = SID,
) -> SignalEvent:
    """Key 1 (Conviction) — warms but does not arm on its own. The liveness window is GRADED to match the
    detector (core = the multi-month hold horizon, flip = short); pass ``liveness`` to override."""
    if liveness is None:
        liveness = (
            DEFAULT_CONFIG.insider_core_alpha_liveness_days
            if grade is Grade.CORE
            else DEFAULT_CONFIG.insider_flip_alpha_liveness_days
        )
    return SignalEvent(
        detector="insider_conviction",
        security_id=security_id,
        role=Role.ENTRY_TRIGGER,
        kind=Kind.INSIDER,
        grade=grade,
        score=score,
        fired=fired,
        label="3 insiders incl. CEO+CFO bought $2.1M open-market (code P), 9d pre-earnings",
        alpha_liveness_days=liveness,
        provenance=[Provenance(source="form4", ref="0001234567-26-000123")],
        asof=ASOF,
    )


def breakout_event(
    grade: Grade = Grade.CORE,
    score: float = 0.70,
    fired: bool = True,
    liveness: int = 10,
    security_id: uuid.UUID = SID,
) -> SignalEvent:
    """Key 2 (Confirmation) — the deliberately-minimal volume-breakout detector. A flip one is the
    light-volume breakout."""
    return SignalEvent(
        detector="volume_breakout",
        security_id=security_id,
        role=Role.ENTRY_TRIGGER,
        kind=Kind.TECHNICAL_BREAKOUT,
        grade=grade,
        flip_reason=FlipReason.LIGHT_VOLUME if grade is Grade.FLIP else None,
        score=score,
        fired=fired,
        label="Breakout from a 9-week base on 2.4x average volume",
        alpha_liveness_days=liveness,
        provenance=[Provenance(source="price", ref="price:DEVCO:2026-06-02")],
        asof=ASOF,
    )


def catalyst_event(
    grade: Grade = Grade.FLIP,
    score: float = 0.5,
    fired: bool = True,
    liveness: int = 400,
    security_id: uuid.UUID = SID,
) -> SignalEvent:
    """Key 1 (Conviction) — a catalyst. Liveness is the relevance HORIZON, DECOUPLED from grade, so a
    provisional (flip) but long-horizon catalyst is hold-worthy (a STARTER), unlike a fast insider flip.
    """
    return SignalEvent(
        detector="catalyst_conviction",
        security_id=security_id,
        role=Role.ENTRY_TRIGGER,
        kind=Kind.CATALYST,
        type=CatalystType.GOV_FUNDING,
        grade=grade,
        score=score,
        fired=fired,
        label="DOE Reactor Pilot Program OTA (provisional, long-horizon)",
        alpha_liveness_days=liveness,
        provenance=[Provenance(source="ratified", ref="https://usaspending.gov/award/DENE0009589")],
        asof=ASOF,
    )


def theme_conviction_event(
    score: float = 0.45,
    fired: bool = True,
    liveness: int = 365,
    security_id: uuid.UUID = SID,
) -> SignalEvent:
    """Key 1 FALLBACK (M5b) — a thesis-level theme conviction the broadcast stamps onto an eligible
    member. ALWAYS flip (capped at starter — belief never mints a core); liveness is the theme's operator
    horizon. Pass one directly (alongside a CORE breakout) to exercise the assembler's theme-armed path.
    """
    return SignalEvent(
        detector="theme_conviction",
        security_id=security_id,
        role=Role.ENTRY_TRIGGER,
        kind=Kind.THEME_CONVICTION,
        grade=Grade.FLIP,
        score=score,
        fired=fired,
        label="Small-scale-nuclear theme conviction (operator-ratified)",
        alpha_liveness_days=liveness,
        provenance=[Provenance(source="ratified", ref="theme:nuclear")],
        asof=ASOF,
    )


def dilution_event(score: float = 0.80, fired: bool = True) -> SignalEvent:
    """A severe risk signal — should block the Armed call on timing without vetoing the thesis."""
    return SignalEvent(
        detector="dilution_clock",
        security_id=SID,
        role=Role.RISK_SIGNAL,
        kind=Kind.DILUTION_RISK,
        grade=None,
        score=score,
        fired=fired,
        label="Runway ~4 months at current burn; recent ATM shelf on file",
        alpha_liveness_days=None,
        provenance=[Provenance(source="xbrl", ref="cash:DEVCO:2026Q1")],
        asof=ASOF,
    )


def insider_sell_event(score: float = 0.45, fired: bool = True) -> SignalEvent:
    """A sub-veto insider-sell cluster RISK signal (Band 03 S1) — counter-case + setup-strength
    haircut ONLY: its score is CAPPED at ``insider_sell_max_score`` (0.60), strictly below
    ``risk_block_severity`` (0.70), so it rides an Armed call rather than withholding it. Grade-blind
    like dilution (``grade=None``) and NOT a de-arm (no ``dearm_grade``)."""
    return SignalEvent(
        detector="insider_sell",
        security_id=SID,
        role=Role.RISK_SIGNAL,
        kind=Kind.INSIDER_SELL,
        grade=None,
        score=score,
        fired=fired,
        label="2 insiders incl. senior officer sold $1,850,000 open-market (code S) across 3 txns",
        alpha_liveness_days=None,
        provenance=[Provenance(source="form4", ref="0001234567-26-000321")],
        asof=ASOF,
    )


def breakdown_event(
    dearm_grade: Grade = Grade.CORE,
    score: float = 0.80,
    fired: bool = True,
    security_id: uuid.UUID = SID,
    asof: date = ASOF + timedelta(days=5),
) -> SignalEvent:
    """A structural-breakdown RISK signal (§2.5/§3.3) — the grade-aware DE-ARM. ``dearm_grade`` is the
    grade of armed entry it de-arms (CORE = a close below the 200d base; FLIP = a close back below the
    8-day breakout base). Carries NO ``grade`` (a risk is ungraded); the de-arm target rides
    ``dearm_grade``. score >= risk_block_severity so it clears the veto gate.

    Fire-dated 5 days AFTER the factory ASOF by default — a break cancels only the confirmations dated
    before it; pass ``asof`` to exercise the concurrent/older (no-de-arm) case.
    """
    return SignalEvent(
        detector="breakdown_core" if dearm_grade is Grade.CORE else "breakdown_flip",
        security_id=security_id,
        role=Role.RISK_SIGNAL,
        kind=Kind.BREAKDOWN,
        dearm_grade=dearm_grade,
        score=score,
        fired=fired,
        label=(
            "Structural break: closed below the 200-day base (a de-arm, not a sell)"
            if dearm_grade is Grade.CORE
            else "Fast breakdown: fell back below the 8-day breakout base (a de-arm, not a sell)"
        ),
        alpha_liveness_days=None,
        provenance=[Provenance(source="price", ref="price:DEVCO:2026-06-20")],
        asof=asof,
    )
