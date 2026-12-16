"""The EDGAR-first discovery orchestrator: the deterministic universe behind the chain draft.

Over the thesis's persisted term set (no LLM call here): EFTS enumerates the distinct CIKs per term
under per-tier hit caps (SIGNAL deep, BROAD shallow), ``master.ids_for_ciks`` resolves each to an
exact master member (invariant #11), and ``classify`` splits PLACED from VERIFY. The output is a
``DiscoveredUniverse``. It sources no number. Completeness-or-fail: no term set, nothing placeable
or an EFTS fault raises, never a silent recall fallback."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import psycopg

from db.session import DEFAULT_TENANT_ID
from domain.enums import TermTier
from domain.settings import get_settings
from domain.thesis import TermSetEntry
from ingest.edgar.fulltext import (
    DiscoveryCoverage,
    DiscoveryUnavailable,
    Filer,
    classify,
    discover,
)
from securities import master

_log = logging.getLogger("alphadeck.discovery")


class DiscoveryNoTerms(DiscoveryUnavailable):
    """The thesis has no produced term set, so discovery has nothing to read. The draft fails
    visibly (503) instead of degrading to model recall; a wiped set reads the same as one never
    produced."""

    def __init__(self) -> None:
        super().__init__("no term set produced for this thesis — run POST .../terms first")


class DiscoveryNoSeeds(DiscoveryUnavailable):
    """A seeds-only draft was asked for but the term set holds no SIGNAL entry. Raised by
    ``execute_draft``'s scope filter before discovery runs, so it costs no EFTS fetch. The message
    is operator-facing and reaches the failed job verbatim."""

    def __init__(self) -> None:
        super().__init__("no SIGNAL seeds — seed terms in the drawer, or run a full draft")


class DiscoveryEmpty(DiscoveryUnavailable):
    """Keyword-gen produced keywords but EFTS returned NOTHING placeable — against a populated master that is a
    BROKEN discovery, not an empty theme. Surfaced (the draft 503s) rather than silently degrading to recall.
    """

    def __init__(self, signal: list[str], broad: list[str]) -> None:
        self.signal, self.broad = list(signal), list(broad)
        super().__init__(
            f"discovery empty despite {len(self.signal)} signal / {len(self.broad)} broad keywords"
        )


@dataclass
class DiscoveredUniverse:
    """The EDGAR-first discovered universe for a thesis: ``placed`` / ``verify`` map ``cik ->
    security_id`` by confidence tier; ``filers`` is the enumerated set (``cik -> Filer``), a
    placeable CIK's Filer labeled from the master row it binds to; ``signal`` / ``broad`` are the
    keyword tiers used."""

    placed: dict[str, UUID] = field(default_factory=dict)
    verify: dict[str, UUID] = field(default_factory=dict)
    filers: dict[str, Filer] = field(default_factory=dict)
    signal: list[str] = field(default_factory=list)
    broad: list[str] = field(default_factory=list)
    # The run's honesty report (#9 rules 2/3): how much of the universe the EFTS enumeration actually covered
    # + which terms hit the cap + which returned ZERO hits (a dead seed that placed no names). ``run_discovery``
    # ALWAYS sets coverage; ``None`` exists only for bare test constructions. All ride the draft report to the
    # operator — display-only run state, never persisted.
    coverage: DiscoveryCoverage | None = None
    capped_terms: list[str] = field(default_factory=list)
    empty_terms: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        """No placeable names — the draft falls back to the recall-only decompose."""
        return not self.placed and not self.verify


def discovered_names(universe: DiscoveredUniverse) -> list[str]:
    """The placeable discovered names (placed then verify), for the tail-sweep's already-found list — so the
    directed sweep looks for what's MISSING, never re-lists the deterministic core."""
    out: list[str] = []
    for cik in (*universe.placed, *universe.verify):
        f = universe.filers.get(cik)
        if f is not None and f.name:
            out.append(f.name)
    return out


def discovery_context(universe: DiscoveredUniverse, tail_sweep: str | None = None) -> str | None:
    """Render the research-context block the organizer arranges: the EDGAR-found names with their
    master ticker (so the reconciler can match them back), verify names tagged, then the tail-sweep
    synthesis. ``None`` when both are empty. No number is emitted."""
    lines: list[str] = []
    for cik in (*universe.placed, *universe.verify):
        f = universe.filers.get(cik)
        if f is None or not f.name:
            continue
        ticker = f" ({f.ticker})" if f.ticker else ""
        tag = "" if cik in universe.placed else " [verify — single broad-keyword hit]"
        lines.append(f"- {f.name}{ticker}{tag}")

    block = ""
    if lines:
        block = "US-listed companies found by EDGAR full-text search:\n" + "\n".join(lines)
    if tail_sweep and tail_sweep.strip():
        prefix = block + "\n\n" if block else ""
        block = prefix + "Additional names (directed web-search tail-sweep):\n" + tail_sweep.strip()
    return block or None


def _relabel_placeable(
    conn: psycopg.Connection,
    filers: dict[str, Filer],
    resolved: dict[str, UUID],
    *,
    tenant_id: UUID,
) -> dict[str, Filer]:
    """Relabel every placeable CIK's Filer with the ticker and name of the master row its
    ``security_id`` binds to, so a shown label never disagrees with its id (an EFTS display string
    can carry a counterparty's identity on a joint filing). The unplaceable tail, and a master gap,
    keep the EFTS label. New Filer objects; ``keywords`` carry over."""
    secs = master.get_many(conn, resolved.values(), tenant_id=tenant_id)
    out = dict(filers)
    for cik, sid in resolved.items():
        s, f = secs.get(sid), filers.get(cik)
        if s is None or f is None:
            continue
        out[cik] = Filer(
            cik=cik,
            name=s.name or f.name,
            ticker=s.ticker or f.ticker,
            keywords=f.keywords,
        )
    return out


def run_discovery(
    conn: psycopg.Connection,
    edgar: Any,
    term_set: list[TermSetEntry],
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    hit_cap: int | None = None,
    broad_hit_cap: int | None = None,
) -> DiscoveredUniverse:
    """Run the EDGAR-first discovery off the thesis's persisted term set: EFTS enumerate,
    CIK-resolve, classify; no LLM call. SIGNAL terms enumerate to ``hit_cap``, BROAD-only terms to
    ``broad_hit_cap`` (``None`` reads the Settings dial); a capped term lands in ``capped_terms``.
    Raises ``DiscoveryNoTerms``, ``DiscoveryEmpty`` or ``DiscoveryDegraded``, never a silent
    fallback. ``edgar`` needs ``get_json``."""
    signal = [e.term for e in term_set if e.tier is TermTier.SIGNAL]
    broad = [e.term for e in term_set if e.tier is TermTier.BROAD]
    if not signal and not broad:
        # No term set yet — discovery has nothing to read. Fail VISIBLY (the draft 503s "produce terms first")
        # rather than silently degrade to recall: an empty term set is not-ready, not an empty theme.
        raise DiscoveryNoTerms()
    settings = get_settings()
    signal_cap = hit_cap if hit_cap is not None else settings.discovery_hit_cap
    broad_cap = broad_hit_cap if broad_hit_cap is not None else settings.discovery_broad_hit_cap
    # PER-TIER CAP: the SHALLOW set is BROAD minus SIGNAL, so a term stored in both tiers enumerates DEEP — a
    # seed hit PLACES a name, and its deep pages are exactly what a low cap silently dropped (#9 rule 4).
    shallow = set(broad) - set(signal)
    # NO bare except-to-empty: that conflated "broke" with "found nothing" and SILENTLY degraded the
    # deterministic layer to model recall. discover() already absorbs transient page failures (retry +
    # skip-one) and raises DiscoveryDegraded only when it couldn't enumerate the universe — let that PROPAGATE
    # so the draft surfaces it; an unexpected error (DB fault / bug) likewise propagates, never masquerades as
    # an empty universe.
    run = discover(
        edgar,
        [*signal, *broad],
        hit_cap=signal_cap,
        broad=shallow,
        broad_hit_cap=broad_cap,
        max_workers=settings.discovery_max_workers,
        degraded_ratio=settings.discovery_degraded_ratio,
    )
    filers = run.filers
    in_master = master.ids_for_ciks(conn, filers.keys(), tenant_id=tenant_id)
    disc = classify(filers, in_master_ids=in_master, signal=signal, broad=broad)
    # BIND-THEN-LABEL (see _relabel_placeable): every placeable CIK now displays the master row it binds to.
    filers = _relabel_placeable(conn, filers, {**disc.placed, **disc.verify}, tenant_id=tenant_id)
    universe = DiscoveredUniverse(
        placed=disc.placed,
        verify=disc.verify,
        filers=filers,
        signal=signal,
        broad=broad,
        coverage=run.coverage,
        capped_terms=run.capped_terms,
        empty_terms=run.empty_terms,
    )
    if universe.is_empty:
        # Keyword-gen produced real keywords but NOTHING placeable came back — against the full master that
        # means discovery BROKE, not that the theme is empty. Fail VISIBLY (the draft 503s) instead of letting
        # the chain quietly fall to model recall — the exact silent failure we are killing.
        _log.warning(
            "discovery: %d signal / %d broad keywords but 0 placeable (raw filers=%d); failing visibly, "
            "not falling back to recall",
            len(signal),
            len(broad),
            len(filers),
        )
        raise DiscoveryEmpty(signal, broad)
    return universe
