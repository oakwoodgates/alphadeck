from __future__ import annotations

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import Field

from domain.base import DomainModel
from domain.enums import Grade, Kind, State, Verdict
from domain.signal import Provenance
from domain.thesis import Catalyst


class KeyState(DomainModel):
    """One of the two keys (Conviction / Confirmation) rendered on the call card."""

    turned: bool
    label: str
    detail: str | None = None


class TriggerRef(DomainModel):
    label: str
    kind: Kind
    grade: Grade | None = None
    # the trigger's fire date (SignalEvent.asof): the market event date (insider = the night its
    # latest Form 4 was public; breakout = the breakout bar date), not when the platform learned of
    # it. The assembler always populates it.
    event_date: date | None = None
    security_id: UUID  # the security this trigger fired on — drives issuer-CIK URL resolution
    sources: list[Provenance] = Field(default_factory=list)


class MemberCall(DomainModel):
    """One basket member's own call, a row of the per-member menu.

    `CallCard.armed_members` holds the members that can arm, best first (``calls.assembler.rank_members``).
    A member with both keys that a risk blocks or a breakdown de-arms is in `risk_withheld_members`
    instead. `watch_members` holds the confirmation-only members, blocked or not. While Managing, the held
    name leads `armed_members` and is on neither other list.

    On an Armed card the card's verdict, three grades, `confidence`, `exit_by` and `arm_until` are those of
    `armed_members[0]`. Its trigger and risk lists cover every member.
    """

    security_id: UUID  # the member; the API resolves it to a ticker (like TriggerRef)
    # armed: the member's verdict; managing: the HELD name (an attributed open position, §4);
    # watch: None (not actionable)
    verdict: Verdict | None = None
    conviction_grade: Grade | None = None
    confirmation_grade: Grade | None = None
    entry_grade: Grade | None = None  # the weaker key — None for a watch member (no conviction)
    confidence: float | None = None  # armed only
    exit_by: date | None = None  # the LIVENESS horizon (hold clock) = the "runway" the ranking uses
    arm_until: date | None = None  # the entry window (confirmation clock)
    # The HOLD clock closing: armed + exit_by runway below `headline_lapsing_soon_days`; ranks below fresh
    # members. Labeled "hold clock closing" — it is NOT the entry window. The wire name stays `lapsing`:
    # renaming it would break every recorded card (strict schema, extra="forbid") and the API contract.
    lapsing: bool = False
    # The ENTRY window closing (Q14): armed + at most `entry_window_closing_sessions` trading sessions left
    # through `arm_until`. Labeled "entry window closing". Display/timing context only — computed from the
    # card's own asof and arm_until (no ambient clock), never an input to state/verdict/grade/ranking.
    entry_window_closing: bool = False
    theme_armed: bool = (
        False  # armed via the THEME-conviction FALLBACK (M5b), not its own conviction
    )
    # The live triggers this member's call rests on. When a break cancelled some of its confirmations and
    # it still stands on others, the cancelled ones are only in the card's `triggers_fired`.
    triggers: list[TriggerRef] = Field(default_factory=list)


class RiskWithheldReason(DomainModel):
    """One risk that keeps a member from arming. ``blocked``: a severe risk, at any grade; ``de_armed``:
    the price closed below the level its entry depends on, which cancelled the confirmations it needed to
    arm. That level is the 200-day average for a core entry and the 8-day breakout base for a flip entry.
    A member can be ``de_armed`` without having armed before, and it is never a sell. ``label`` is the
    risk's own words; its sources are on the matching ``risk_signals`` row.
    """

    effect: Literal["blocked", "de_armed"]
    label: str
    kind: Kind
    event_date: date


class RiskWithheldMember(DomainModel):
    """A member that could arm but for a risk, with every risk that withholds it."""

    security_id: UUID
    reasons: list[RiskWithheldReason] = Field(min_length=1)


class CallCard(DomainModel):
    """The opinionated, auditable call — a pure function of (thesis, events, asof), recomputed on read.

    This is the domain shape. The API response contract (CallCardResponse, M3) is kept separate so the
    wire shape can resolve provenance to URLs without coupling the frontend to the domain schema.
    """

    thesis_id: UUID
    asof: date
    state: State
    verdict: Verdict
    conviction_grade: Grade | None = None  # the thesis quality (the conviction key)
    # The highest grade among the headline member's confirmations, or the whole card's when no member can
    # arm. A 52-week breakout is core and a laggard is flip. An 8-day breakout is core when it is
    # volume-backed and does not close weak, else flip.
    confirmation_grade: Grade | None = None
    entry_grade: Grade | None = None  # the action/size grade (the weaker key) — drives the verdict
    armed_security_id: UUID | None = None  # the co-located security that armed (None unless Armed)
    expression: str
    exit_by: date | None = None  # the HOLD horizon (conviction key); drives the catalyst surface
    # The last day of the ENTRY window (confirmation key). The arm lapses on the first night whose next
    # session is after it: the night of this date, or the last session before it when it is not a session.
    arm_until: date | None = None
    catalyst_surface: list[Catalyst] = Field(default_factory=list)
    # Confidence is an ARMED-state metric (§7) — the Armed card's bar. None for a not-yet card
    # (Incubating/Warming) and for Managing (which renders the position, not a confidence bar).
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    key_conviction: KeyState
    key_confirmation: KeyState
    triggers_fired: list[TriggerRef] = Field(default_factory=list)
    risk_signals: list[TriggerRef] = Field(
        default_factory=list
    )  # fired risk signals (with provenance)
    missing: list[str] = Field(default_factory=list)
    counter_case: str = ""
    safe_sleeve: str | None = None
    # The per-member menu; `MemberCall` says who is on each list
    armed_members: list[MemberCall] = Field(default_factory=list)
    watch_members: list[MemberCall] = Field(default_factory=list)
    # Members a risk withholds from arming, in the armed list's order; on neither list above. A held
    # member leads `armed_members` instead. Empty on a card stored before the field existed.
    risk_withheld_members: list[RiskWithheldMember] = Field(default_factory=list)
