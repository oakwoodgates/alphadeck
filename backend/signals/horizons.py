"""The horizon registry: where the point-in-time view's read bounds come from.

A bounded fact table is prefetched with an event-time floor (``valid_from >= asof - bound``). The
floor is derived, never hand-typed, because a reader that reads past it would silently truncate rows
and change a verdict. Every reader declares its max horizon per table; the bound is
``max(declared) + MARGIN_DAYS``, unbounded when any reader declares ``None`` or none declares the
table. Only ``BOUNDED_TABLES`` are ever floored.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from db.bitemporal import _FACT_IDENTITY
from domain.config import CallConfig
from signals import laggard, registered_detectors, split_hold, thesis_catalyst
from signals.display import registered_display_members, relative_strength, theme_breadth

# Slack ABOVE the max declared horizon. Why a margin exists at all: the dials are CALENDAR days counted
# back from asof, while a reader's true need is expressed in the tape's BAR dates (a lookback window's
# first bar, a cluster window's oldest buy) — the floor must sit comfortably before any bar a reader can
# legitimately ask for, never on top of it. A named constant so the slack is one review-visible number.
MARGIN_DAYS = 30

# The tables a PIT may floor. Every other fact table is read unbounded regardless of declarations.
BOUNDED_TABLES: frozenset[str] = frozenset({"fact_price_eod", "fact_insider_txn"})


def derive_bounds(declarations: Iterable[Mapping[str, int | None]]) -> dict[str, int | None]:
    """The PIT read bound per bounded table from a set of reader declarations (pure).

    For each table in ``BOUNDED_TABLES``: ``None`` (unbounded) when no reader declares it or ANY reader
    declares ``None``; else ``max(declared days) + MARGIN_DAYS``. An unknown table name in a
    declaration fails loud (a typo must never quietly leave a table unbounded)."""
    decls = list(declarations)
    for d in decls:
        for table in d:
            if table not in _FACT_IDENTITY:
                raise ValueError(f"horizon declared for an unknown fact table: {table!r}")
    out: dict[str, int | None] = {}
    for table in sorted(BOUNDED_TABLES):
        seen = [d[table] for d in decls if table in d]
        if not seen or any(v is None for v in seen):
            out[table] = None
        else:
            out[table] = max(seen) + MARGIN_DAYS
    return out


def call_horizons(cfg: CallConfig) -> list[Mapping[str, int | None]]:
    """Every reader the CALL PIT serves: the registered detectors, ``laggard``, ``thesis_catalyst``
    and ``split_hold``, each evaluated against the cfg the assembler will run with.
    """
    return [d.horizons(cfg) for d in registered_detectors()] + [
        laggard.HORIZONS(cfg),
        thesis_catalyst.HORIZONS(cfg),
        split_hold.HORIZONS(cfg),
    ]


def call_bounds(cfg: CallConfig) -> dict[str, int | None]:
    """The CALL PIT's read bounds (``pipeline.call_for_thesis``) — derived, never hand-typed."""
    return derive_bounds(call_horizons(cfg))


def display_horizons() -> list[Mapping[str, int | None]]:
    """Every reader the DISPLAY PIT serves: the registered display members + the thesis-level
    ``theme_breadth`` and the supersector RS rollup."""
    return [m.horizons for m in registered_display_members()] + [
        theme_breadth.HORIZONS,
        relative_strength.SECTOR_RS_HORIZONS,
    ]


def display_bounds() -> dict[str, int | None]:
    """The DISPLAY PIT's read bounds (the ``/display-signals`` route) — derived, never hand-typed."""
    return derive_bounds(display_horizons())


INSIDER_TABLE = "fact_insider_txn"


def insider_signal_codes(cfg: CallConfig) -> dict[str, int | None]:
    """``{Form 4 code: furthest-back days before asof any call detector reading that code uses}``,
    derived from each detector declaring ``fact_insider_txn`` (max per code; ``None`` wins). The
    amendment classifier's signal code set. A detector reading the table without ``txn_codes``
    raises; a role reader (``reads_insider_roles``) adds no code.
    """
    out: dict[str, int | None] = {}
    for det in registered_detectors():
        h = det.horizons(cfg)
        if INSIDER_TABLE not in h:
            continue  # quiet: this detector reads no insider rows
        if not det.txn_codes:
            if det.reads_insider_roles:
                continue  # quiet: a role reader reads WHO filed, never a code's trade: it adds no signal code
            raise ValueError(
                f"detector {det.name!r} reads {INSIDER_TABLE} but declares no txn_codes — the amendment "
                "classifier cannot know which rows it reads"
            )
        days = h[INSIDER_TABLE]
        for code in det.txn_codes:
            if code in out and out[code] is None:
                continue  # quiet: already unbounded, which no other window can widen
            prior = out.get(code)
            out[code] = None if days is None else max(days, prior or 0)
    return out


# The Form 4/A REVIEW LINE (what an unresolvable amendment is owed the operator for) reads these per-code windows:
# a row of code ``c`` is owed only when a LIVE call or an EDITION page can read it — dated on/after (the earliest
# edition night − ``insider_signal_codes(cfg)[c]``), or inside today's window
# (``domain.insider_amendments.review_line``). A row only a backtest reads is not owed.
