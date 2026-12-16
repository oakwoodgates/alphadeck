"""Does a filing call off a listed split? The one matcher, pure (no clock, settings or I/O): the
caller passes a ``CalloffRule``. A filing ``s`` calls off a listed split under ``rule`` when (1) it
carries call-off wording (``s.calloff``), (2) its form is in ``rule.forms``, (3) it was filed in
``[announced_on, first_session + rule.after_days]`` and (4) the ratio rule passes: ``any``, or
``same`` (``states_ratio``). The warning and the demote (``demote_rule``, applied by
``refuse_called_off``) are this test under two rules.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal

from domain.splits import (
    LIVE_STATUSES,
    STATUS_NEEDS_REVIEW,
    CallOff,
    SecEvidence,
    SplitDecision,
    same_ratio,
)

RATIO_ANY = "any"
RATIO_SAME = "same"
RATIO_RULES = (RATIO_ANY, RATIO_SAME)

# the demote's fixed rule (``demote_rule``): a same-ratio call-off filed on or before the first session
DEMOTE_RATIO = RATIO_SAME
DEMOTE_AFTER_DAYS = 0
# a demoted decision's note quotes the call-off's passage to this many characters (``refuse_called_off``)
CALLED_OFF_PASSAGE_MAX = 200


@dataclass(frozen=True)
class CalloffRule:
    """Which call-offs count: the filing's ``forms``, how many days past the first session the window reaches
    (``after_days``, 0 or more) and the ratio rule (``ratio``: ``any`` or ``same``, ``RATIO_RULES``). Forms
    compare exactly (``8-K/A`` is its own form)."""

    forms: tuple[str, ...]
    after_days: int
    ratio: str

    def __post_init__(self) -> None:
        if isinstance(self.forms, str):
            raise TypeError("forms is a sequence of form names, not one string")
        object.__setattr__(self, "forms", tuple(self.forms))
        if self.ratio not in RATIO_RULES:
            raise ValueError(f"ratio must be one of {RATIO_RULES}, not {self.ratio!r}")
        if self.after_days < 0:
            raise ValueError(f"after_days must be 0 or more, not {self.after_days}")


def demote_rule(forms: Iterable[str]) -> CalloffRule:
    """The demote's rule: ``forms`` are the caller's (the same setting as the warning's); the rest is fixed."""
    return CalloffRule(forms=tuple(forms), after_days=DEMOTE_AFTER_DAYS, ratio=DEMOTE_RATIO)


def states_ratio(c: CallOff | None, ratio_from: Decimal, ratio_to: Decimal) -> bool:
    """THE exact-ratio test on a call-off: does call-off ``c`` (a filing's ``SecEvidence.calloff``; ``None`` = none)
    state the ratio ``ratio_from`` -> ``ratio_to``, both sides, exactly as fractions (``domain.splits.same_ratio``)?
    The matcher's ``same`` rule and its order ask it; any other reader of a call-off's ratio asks it too.
    """
    return (
        c is not None
        and c.has_ratio
        and same_ratio(c.ratio_from, c.ratio_to, ratio_from, ratio_to)  # type: ignore[arg-type]
    )


def calls_off(
    s: SecEvidence,
    *,
    ratio_from: Decimal,
    ratio_to: Decimal,
    first_session: date,
    announced_on: date,
    rule: CalloffRule,
) -> bool:
    """Does filing ``s`` call off the listed split under ``rule`` (the module docstring's four conditions)?"""
    if s.calloff is None or s.form not in rule.forms:
        return False
    if not announced_on <= s.filed <= first_session + timedelta(days=rule.after_days):
        return False
    return rule.ratio == RATIO_ANY or states_ratio(s.calloff, ratio_from, ratio_to)


def called_off(
    filings: Sequence[SecEvidence],
    *,
    ratio_from: Decimal,
    ratio_to: Decimal,
    first_session: date,
    announced_on: date,
    rule: CalloffRule,
) -> list[SecEvidence]:
    """The filings that call off the listed split (``calls_off``): those stating its ratio first, then by filing
    date and accession. Empty when none does."""
    hits = [
        s
        for s in filings
        if calls_off(
            s,
            ratio_from=ratio_from,
            ratio_to=ratio_to,
            first_session=first_session,
            announced_on=announced_on,
            rule=rule,
        )
    ]
    return sorted(
        hits,
        key=lambda s: (not states_ratio(s.calloff, ratio_from, ratio_to), s.filed, s.accession),
    )


def demoting(
    d: SplitDecision, filings: Sequence[SecEvidence], forms: Iterable[str]
) -> list[SecEvidence]:
    """The filings among ``filings`` that call off decision ``d`` under the demote's rule (``demote_rule(forms)``):
    its ratio and first session, announced on its SEC filing's date, else its ``valid_from`` (what its listed row's
    ``sec_filed`` / ``valid_from`` hold, so a decision and its row map onto the matcher alike). Matcher order.
    """
    return called_off(
        filings,
        ratio_from=d.ratio_from,
        ratio_to=d.ratio_to,
        first_session=d.effective_date,
        announced_on=d.sec.filed if d.sec is not None else d.valid_from,
        rule=demote_rule(forms),
    )


def called_off_said(s: SecEvidence) -> str:
    """The demoted decision's note: the filing, and its call-off passage (whitespace collapsed, cut to
    ``CALLED_OFF_PASSAGE_MAX`` characters)."""
    passage = " ".join((s.calloff.passage if s.calloff is not None else "").split())
    if len(passage) > CALLED_OFF_PASSAGE_MAX:
        passage = passage[: CALLED_OFF_PASSAGE_MAX - 1].rstrip() + "\u2026"
    head = f"Called off: {s.form} {s.accession} (filed {s.filed.isoformat()})"
    return f"{head} \u2014 {passage}" if passage else f"{head}."


def refuse_called_off(
    d: SplitDecision, read: Sequence[SecEvidence], forms: Iterable[str]
) -> SplitDecision:
    """THE DEMOTE at decision time: an announced or confirmed decision that a filing in ``read`` calls off under the
    demote's rule (``demoting``) comes back ``needs_review``, unconfirmed, its note naming the earliest such filing
    and its passage; nothing else in it moves. Any other decision is returned as it is. The caller holds the switch
    (``split_calloff_demote``) and the forms (``split_calloff_forms``)."""
    if d.status not in LIVE_STATUSES:
        return d
    hits = demoting(d, read, forms)
    if not hits:
        return d
    return replace(
        d,
        status=STATUS_NEEDS_REVIEW,
        confirmed_via=None,
        note=f"{d.note} {called_off_said(hits[0])}",
    )
