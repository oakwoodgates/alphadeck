"""A card's own counting catalyst entries, read into its call (``docs/CALL_LOGIC.md``).

Pure read side of ``fact_thesis_catalyst``: no connection, clock or network. An entry naming
members reaches the catalyst detector through ``ThesisCatalystView``, shaped like a
``fact_catalyst`` row; an entry naming none becomes a theme-conviction fact (``whole_card_facts``).
Each card builds its view from its own entries, so an entry never reaches another card. Provenance
source is ``thesis_catalyst``, with the citation as the ref.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any
from uuid import UUID

from domain.config import CallConfig
from repositories.thesis_catalyst_repo import SOURCE, counting

OPERATOR_SOURCE = SOURCE  # "thesis_catalyst": the provenance source of an operator version
DETAIL_KEY = (
    "_provenance_detail"  # a fact key the catalyst detector turns into the provenance detail
)


def counting_entries(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The counting entries among a card's as-of versions (either engine), members normalized to a
    ``frozenset[UUID]``, ordered by entry id. Pure (``thesis_catalyst_repo.counting``)."""
    return counting(rows)


def _night(value: Any) -> str:
    return value.isoformat() if isinstance(value, date) else str(value)


def member_fact(entry: dict[str, Any]) -> dict[str, Any]:
    """One entry as a company-catalyst fact (the ``fact_catalyst`` row shape the detector reads): its night is
    its ``valid_from``, its horizon its relevant-until date, its provenance ``thesis_catalyst`` + its citation.
    """
    return {
        "valid_from": entry["valid_from"],
        "horizon_end": entry["relevant_until"],
        "grade": entry["grade"],
        "label": entry["label"],
        "source": entry["source"],
        "source_ref": entry["citation"],
        "catalyst_type": None,
        DETAIL_KEY: {
            "entry_id": str(entry["entry_id"]),
            "counts_from": _night(entry["valid_from"]),
        },
    }


def whole_card_facts(entries: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The whole-card entries (no member named) as theme-conviction facts, the shape the theme broadcast has always
    read: ``valid_from``, ``horizon_end``, ``grade``, ``label``, ``source``, ``source_ref``.
    """
    return [
        {
            "valid_from": e["valid_from"],
            "horizon_end": e["relevant_until"],
            "grade": e["grade"],
            "label": e["label"],
            "source": e["source"],
            "source_ref": e["citation"],
        }
        for e in entries
        if not e["security_ids"]
    ]


class ThesisCatalystView:
    """The point-in-time view one CARD's detectors read: ``catalyst_facts(security_id)`` is the wrapped view's
    platform catalysts (unchanged, first) plus this card's counting entries that name ``security_id``; every other
    accessor and attribute is the wrapped view's. Pure: it holds the entries it was given and reads nothing else.
    """

    def __init__(self, inner: Any, entries: Sequence[dict[str, Any]]) -> None:
        self._inner = inner
        self._by_member: dict[UUID, list[dict[str, Any]]] = {}
        for e in entries:
            for sid in sorted(e["security_ids"], key=str):
                self._by_member.setdefault(sid, []).append(member_fact(e))

    @property
    def asof(self) -> date:
        return self._inner.asof

    @property
    def known_at(self) -> Any:
        return self._inner.known_at

    def catalyst_facts(self, security_id: UUID) -> list[dict[str, Any]]:
        return [*self._inner.catalyst_facts(security_id), *self._by_member.get(security_id, ())]

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def HORIZONS(
    cfg: CallConfig,
) -> dict[str, int | None]:  # noqa: N802 — the registry's module-level name
    """The READ-HORIZON declaration (``signals/horizons.py``) for this THESIS-LEVEL reader: the card's counting
    entries are read UNBOUNDED (``None``): liveness selects from the full as-of tape."""
    return {"fact_thesis_catalyst": None}
