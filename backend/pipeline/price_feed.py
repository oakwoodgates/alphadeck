"""The nightly pass's price-feed expectations: which price-leg 404s are expected rather than errors.

A price-leg 404 (``NameResult.price_not_found``) on a name whose stopped tape is closed or
acknowledged unpriceable is expected: it leaves the name's errors, so it does not make
``ingest_fresh`` false or page, and stays visible as an ``ExpectedPriceMiss``. Any other failure
stays loud. The fetch still runs: the classification derives from the tape, so skipping it would
make "closed" self-perpetuating.

Pure: no DB, no network, no clock.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING
from uuid import UUID

from domain.feed_kinds import PRICE, feed_kind
from pipeline.name_errors import MAX_ERROR_CHARS

if TYPE_CHECKING:  # keep the layering one-way (no runtime import of the ingest unit)
    from pipeline.ingest_thesis import NameResult
    from pipeline.tape_health import StaleTape

# The two reasons a price 404 is expected (wire strings — they ride the artifact; never reformat them)
EXPECTED_CLOSED = "closed"
EXPECTED_ACKNOWLEDGED = "acknowledged"


@dataclass(frozen=True)
class ExpectedPriceMiss:
    """One name whose price-leg 404 was EXPECTED tonight: ``reason`` is ``closed`` (T1 classified the tape
    closed) or ``acknowledged`` (the operator acknowledged it unpriceable); ``error`` is the vendor message
    that was excused (clipped like a name error), kept so the excuse is auditable."""

    security_id: UUID
    ticker: str | None
    reason: str
    error: str

    def to_json(self) -> dict:
        return {
            "security_id": str(self.security_id),
            "ticker": self.ticker,
            "reason": self.reason,
            "error": self.error,
        }


def _clip(s: str) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= MAX_ERROR_CHARS else s[: MAX_ERROR_CHARS - 1] + "…"


def mark_acknowledged(
    rows: Iterable[StaleTape], acknowledged: Collection[UUID]
) -> tuple[StaleTape, ...]:
    """Q8 — mark each UNPRICEABLE price row whose security the operator acknowledged
    (``acknowledged`` = the active ``price_feed_ack`` security ids). Only an unpriceable row can be marked:
    an acknowledgment never silences a closed, renamed or plain feed-gap row (a name that HAD bars and
    stopped is a feed gap, whatever was acknowledged when it had none). Order preserved."""
    ack = set(acknowledged)
    return tuple(
        replace(s, acknowledged=True) if s.unpriceable and s.security_id in ack else s for s in rows
    )


def expected_miss_reasons(rows: Iterable[StaleTape]) -> dict[UUID, str]:
    """``security_id -> reason`` for every PRICE row whose 404 is expected tonight: CLOSED (T1) or
    ACKNOWLEDGED unpriceable (Q8). A renamed or a plain feed-gap row is never here — its 404 is the news.
    """
    out: dict[UUID, str] = {}
    for s in rows:
        if feed_kind(s.kind).key != PRICE.key:
            continue  # quiet: another feed's row; only a price 404 can be excused here
        if s.closed:
            out.setdefault(s.security_id, EXPECTED_CLOSED)
        elif s.acknowledged:
            out.setdefault(s.security_id, EXPECTED_ACKNOWLEDGED)
    return out


def excuse_expected_misses(
    names: Sequence[NameResult], reasons: Mapping[UUID, str]
) -> tuple[list[NameResult], tuple[ExpectedPriceMiss, ...]]:
    """Strip the expected price 404s out of ``names`` (one thesis's ingest results).

    A name is excused only when its security is in ``reasons`` and its price leg failed with a
    vendor 404; its ``price`` entry then leaves ``leg_errors`` and ``error`` is rebuilt from the
    rest (``None`` when nothing remains). Returns the rewritten list and one ``ExpectedPriceMiss``
    per security. Pure."""
    out: list[NameResult] = []
    misses: dict[UUID, ExpectedPriceMiss] = {}
    for r in names:
        reason = reasons.get(r.security_id)
        price_msgs = [m for leg, m in (r.leg_errors or ()) if leg == "price"]
        if reason is None or not getattr(r, "price_not_found", False) or not price_msgs:
            out.append(r)
            continue  # quiet: nothing to excuse; the result is kept as it was
        rest = tuple((leg, m) for leg, m in r.leg_errors if leg != "price")
        out.append(
            replace(
                r,
                error="; ".join(f"{leg}: {m}" for leg, m in rest) or None,
                leg_errors=rest,
            )
        )
        misses.setdefault(
            r.security_id,
            ExpectedPriceMiss(r.security_id, r.ticker, reason, _clip(price_msgs[0])),
        )
    return out, tuple(misses.values())
