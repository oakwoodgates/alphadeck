from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

from pydantic import Field, model_validator

from domain.base import DomainModel
from domain.enums import CatalystType, FlipReason, Grade, Kind, Role


class Provenance(DomainModel):
    """A pointer to the source + the computation behind a signal.

    Invariant #6 (show the work): every trigger traces to a computation, never the model's say-so.
    """

    source: str  # "form4" | "price" | "xbrl" | ...
    ref: str  # EDGAR accession / "price:CCJ:2026-06-02"
    evidence_id: UUID | None = None  # FK to an evidence row once materialized
    detail: dict[str, Any] = Field(default_factory=dict)  # the computation inputs


class SignalEvent(DomainModel):
    """A detector's output: f(point_in_time_data, security_id, asof, cfg) -> SignalEvent (CALL_LOGIC §1).

    Detectors are pure: no implicit "now" — time is always the `asof` parameter.
    """

    detector: str
    security_id: UUID
    role: Role
    kind: Kind
    type: CatalystType | None = None
    grade: Grade | None = None  # None when role=risk_signal
    # The entry grade a break targets (CALL_LOGIC §2). A break that scores at least
    # ``risk_block_severity`` cancels a member's confirmations dated before it while the member's entry
    # grade is this one; a later or same-day confirmation stands. Only the breakdown detectors set it,
    # though the validator allows it on any risk signal. It is not the signal's own strength: a risk
    # carries no ``grade``.
    dearm_grade: Grade | None = None
    # Why a flip-grade confirmation is not core. Card words only: no state, grade or score reads it. None
    # on every other event, and on a flip trigger that gives no reason.
    flip_reason: FlipReason | None = None
    score: float = Field(ge=0.0, le=1.0)
    fired: bool
    label: str
    alpha_liveness_days: int | None = Field(default=None, ge=1)  # drives exit_by; positive when set
    provenance: list[Provenance] = Field(default_factory=list)
    asof: date

    @model_validator(mode="after")
    def _event_contract(self) -> "SignalEvent":
        # Taxonomy + trust contract (§1/§3 and invariants #3/#6): risks are ungraded; a fired entry
        # trigger is graded and bounded by a positive alpha horizon; every fired output shows its source.
        if self.role == Role.RISK_SIGNAL and self.grade is not None:
            raise ValueError("a risk_signal must not carry a grade")
        if self.role == Role.ENTRY_TRIGGER and self.fired and self.grade is None:
            raise ValueError("a fired entry_trigger must carry a grade (flip|core)")
        if self.role == Role.ENTRY_TRIGGER and self.fired and self.alpha_liveness_days is None:
            raise ValueError("a fired entry_trigger must carry alpha_liveness_days")
        # dearm_grade is a de-arm TARGET, meaningful only on a risk signal (an entry trigger never
        # de-arms). Kept off entry triggers so it can never be confused with the entry's own grade.
        if self.dearm_grade is not None and self.role != Role.RISK_SIGNAL:
            raise ValueError(
                "dearm_grade is a risk-signal de-arm target, not valid on an entry trigger"
            )
        if self.flip_reason is not None and (
            self.role != Role.ENTRY_TRIGGER or self.grade != Grade.FLIP
        ):
            raise ValueError("flip_reason is valid only on a flip-grade entry trigger")
        if self.fired and not self.provenance:
            raise ValueError("a fired signal must carry provenance")
        return self
