"""A card's short name (``dashboards/card_names.py``)."""

from __future__ import annotations

from uuid import UUID

from dashboards.card_names import short_card_names

ONE, TWO, THREE = (UUID(int=n) for n in (1, 2, 3))


def test_short_card_names_never_read_the_same():
    names = {ONE: "Grid: poles (north)", TWO: "Grid: wires", THREE: "Solar: glass"}
    assert short_card_names(names) == {ONE: "Grid: poles", TWO: "Grid: wires", THREE: "Solar"}
