"""The narrative→chain resolver (Slice 5a) — exact membership decides; the model only suggests.

These pin INVARIANT #11 at the resolver: a name auto-places ONLY on a unique exact ticker/name master match;
a token/partial match (the homonym trap) falls to the operator's pick; an unknown name is ABSENT. No write,
no number — a placed name is still unscored until the operator extract→ratifies it (covered elsewhere).
"""

from __future__ import annotations

import uuid
from datetime import date

import pytest

from db.session import DEFAULT_TENANT_ID
from ingest.edgar.fulltext import Filer
from securities import master
from workbench.chain_draft import (
    _CANDIDATE_LIMIT,
    PlacementStatus,
    ProposedPlacement,
    ProposedSegment,
    resolve_discovered_chain,
    resolve_placements,
)
from workbench.discovery import DiscoveredUniverse


def _insert(db, ticker, *, name=None, cik=None, exchange=None) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, exchange, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, ticker, name, cik, exchange, date(2026, 1, 1)),
        )
    db.commit()
    return sid


def _seg(*placements: ProposedPlacement, label="Reactor developers", descriptor=None):
    return ProposedSegment(label=label, descriptor=descriptor, placements=list(placements))


def test_exact_ticker_match_autoplaces(db):
    """A model best-guess ticker that EXACTLY equals a master ticker → auto-place with the MASTER row's id
    (the usability path that carries clean proposals). The id is the master's, never the model's string.
    """
    oklo = _insert(db, "OKLO", name="Oklo Inc.", cik="0001849056")
    chain = resolve_placements(
        db,
        [_seg(ProposedPlacement(name="Oklo Inc.", ticker="OKLO", prose="the reactor developer"))],
        tenant_id=DEFAULT_TENANT_ID,
    )
    (p,) = chain.placements
    assert p.status is PlacementStatus.PLACED
    assert p.security_id == oklo
    assert p.segment == "Reactor developers" and p.prose == "the reactor developer"


def test_exact_name_match_autoplaces_without_a_ticker(db):
    """No ticker, but the proposed name EXACTLY equals a master name (unique) → auto-place."""
    leu = _insert(db, "LEU", name="Centrus Energy Corp.")
    chain = resolve_placements(
        db, [_seg(ProposedPlacement(name="Centrus Energy Corp."))], tenant_id=DEFAULT_TENANT_ID
    )
    (p,) = chain.placements
    assert p.status is PlacementStatus.PLACED and p.security_id == leu


def test_bare_name_matching_several_rows_is_ambiguous_not_placed(db):
    """The homonym trap ('$48B Oklo Technologies'): a bare name that substring-matches MULTIPLE master rows
    is never auto-placed — it becomes an operator pick, each candidate carrying ticker + CIK to disambiguate.
    """
    _insert(db, "OKLO", name="Oklo Inc.", cik="0001849056")
    _insert(db, "OKT", name="Oklo Technologies Inc.", cik="0009999999")
    chain = resolve_placements(
        db, [_seg(ProposedPlacement(name="Oklo"))], tenant_id=DEFAULT_TENANT_ID
    )
    (p,) = chain.placements
    assert p.status is PlacementStatus.AMBIGUOUS
    assert p.security_id is None
    assert {c.ticker for c in p.candidates} == {"OKLO", "OKT"}
    assert all(c.cik for c in p.candidates)  # CIK surfaced for sight-disambiguation


def test_lone_partial_match_is_ambiguous_not_placed(db):
    """A LONE substring/token match is NOT membership — it falls to the operator's pick, never auto-placed.
    Auto-place rests only on an EXACT ticker or EXACT name, never on a token-overlap judgment call.
    """
    _insert(db, "OKLO", name="Oklo Inc.")
    chain = resolve_placements(
        db, [_seg(ProposedPlacement(name="Oklo"))], tenant_id=DEFAULT_TENANT_ID
    )
    (p,) = chain.placements
    assert p.status is PlacementStatus.AMBIGUOUS and p.security_id is None
    assert [c.ticker for c in p.candidates] == ["OKLO"]


# Ten rows whose tickers sort before LAKE and whose names contain "Lake Corp" at a word start: the substring
# net for "Lake Corp" is full (cap 10) before it reaches the LAKE row, ranked or not (S30).
_LAKE_NEIGHBORS = [
    ("ALKA", "Alpine Lake Corp"),
    ("BLKC", "Blue Lake Corp"),
    ("CLKC", "Clear Lake Corp"),
    ("DLKC", "Deep Lake Corp"),
    ("ELKC", "East Lake Corp"),
    ("FLKC", "Fox Lake Corp"),
    ("GLKC", "Grand Lake Corp"),
    ("HLKC", "High Lake Corp"),
    ("ILKC", "Indian Lake Corp"),
    ("JLKC", "Jade Lake Corp"),
]


def _seed_lake_neighbors(db, n=10):
    for t, name in _LAKE_NEIGHBORS[:n]:
        _insert(db, t, name=name)


def test_exact_name_past_the_candidate_cut_still_places(db):
    """S30: the unique exact-name row sorts past the 10-row substring net. The exact signal is its own query, so
    it still auto-places (it used to fall to a pick list that did not even offer it)."""
    _seed_lake_neighbors(db)
    lake = _insert(db, "LAKE", name="Lake Corp")
    chain = resolve_placements(
        db, [_seg(ProposedPlacement(name="Lake Corp"))], tenant_id=DEFAULT_TENANT_ID
    )
    (p,) = chain.placements
    assert p.status is PlacementStatus.PLACED and p.security_id == lake


def test_second_exact_row_past_the_cut_keeps_the_name_ambiguous(db):
    """INVARIANT #11: a name shared by two rows is not unique, even when one of them sorts past the substring
    net's cut (it used to look unique inside the slice and auto-place). Both exact rows lead the pick list.
    """
    _seed_lake_neighbors(db, n=9)
    first = _insert(db, "ALKE", name="Lake Corp")  # inside the first ten
    second = _insert(db, "LAKE", name="Lake Corp")  # eleventh alphabetically
    chain = resolve_placements(
        db, [_seg(ProposedPlacement(name="Lake Corp"))], tenant_id=DEFAULT_TENANT_ID
    )
    (p,) = chain.placements
    assert p.status is PlacementStatus.AMBIGUOUS and p.security_id is None
    assert [c.security_id for c in p.candidates[:2]] == [first, second]


def test_ticker_name_contradiction_past_the_cut_is_ambiguous(db):
    """INVARIANT #11: the ticker resolves to one row and the exact name to another that sorts past the cut. The
    contradiction is seen, so it goes to the pick list (it used to auto-place on the ticker's row).
    """
    _seed_lake_neighbors(db)
    lake = _insert(db, "LAKE", name="Lake Corp")
    smr = _insert(db, "SMR", name="NuScale Power Corporation")
    chain = resolve_placements(
        db, [_seg(ProposedPlacement(name="Lake Corp", ticker="SMR"))], tenant_id=DEFAULT_TENANT_ID
    )
    (p,) = chain.placements
    assert p.status is PlacementStatus.AMBIGUOUS and p.security_id is None
    assert {c.security_id for c in p.candidates} == {lake, smr}


def test_blank_name_never_places_on_a_nameless_row(db):
    """A blank proposed name carries no exact-name signal: it never auto-places on a row whose name is empty."""
    _insert(db, "XNUL", name=None)
    chain = resolve_placements(
        db, [_seg(ProposedPlacement(name="  "))], tenant_id=DEFAULT_TENANT_ID
    )
    (p,) = chain.placements
    assert p.status is not PlacementStatus.PLACED and p.security_id is None


def test_pick_list_exact_rows_then_ranked_net(db):
    """The pick list orders, never decides: every exact-name row first (by ticker), then the ranked substring net
    (a name word that starts with the query before an inner substring), deduped."""
    _insert(db, "ALKX", name="Unlake Corp Holdings")  # inner substring (rank 3)
    _insert(db, "BLKC", name="Blue Lake Corp")  # a name word starts with it (rank 2)
    lake = _insert(db, "LAKE", name="Lake Corp")
    lakew = _insert(db, "LAKEW", name="Lake Corp")
    chain = resolve_placements(
        db, [_seg(ProposedPlacement(name="Lake Corp"))], tenant_id=DEFAULT_TENANT_ID
    )
    (p,) = chain.placements
    assert p.status is PlacementStatus.AMBIGUOUS
    assert [c.ticker for c in p.candidates] == ["LAKE", "LAKEW", "BLKC", "ALKX"]
    assert [c.security_id for c in p.candidates[:2]] == [lake, lakew]
    # no CIK on the exact rows: not known to be one company, so no label and no note (S32)
    assert all(c.kind is None for c in p.candidates) and p.pick_note is None


def _pre_s32_candidate_ids(db, name: str) -> list[uuid.UUID]:
    """The pick list's membership as the resolver built it before S32: every exact-name row, then the ranked
    substring net (cap ``_CANDIDATE_LIMIT``), deduped. S32 may only reorder this list."""
    exact = master.exact_name_matches(db, name, tenant_id=DEFAULT_TENANT_ID)
    net = master.search(db, name, tenant_id=DEFAULT_TENANT_ID, limit=_CANDIDATE_LIMIT, ranked=True)
    ids = {c.id for c in exact}
    return [c.id for c in exact] + [c.id for c in net if c.id not in ids]


def test_one_company_lines_stay_ambiguous_with_the_common_first_and_the_same_candidates(db):
    """S32: a proposed name with no ticker that matches the common, the preferred and the warrants of ONE company
    (XHBR, XHBR-PB and XHBR-WS share its exact name). It STAYS AMBIGUOUS with no security_id
    (#10 / #11: the person still clicks); the common is listed first and every line is labeled; and the candidate
    set is exactly the pre-S32 one, only reordered (#9: membership and the pick cap are untouched).
    """
    name = "Harborline Shipping Inc."
    cik = "0001990001"
    pref = _insert(db, "XHBR-PB", name=name, cik=cik, exchange="NYSE")
    warr = _insert(db, "XHBR-WS", name=name, cik=cik, exchange="NYSE")
    common = _insert(db, "XHBR", name=name, cik=cik, exchange="NYSE")
    other_co = _insert(db, "XHBH", name="Harborline Shipping Inc. Holdings", cik="0001990014")
    before = _pre_s32_candidate_ids(db, name)

    chain = resolve_placements(
        db, [_seg(ProposedPlacement(name=name))], tenant_id=DEFAULT_TENANT_ID
    )
    (p,) = chain.placements
    assert p.status is PlacementStatus.AMBIGUOUS and p.security_id is None
    after = [c.security_id for c in p.candidates]
    assert sorted(after) == sorted(before) and len(after) == len(before)  # same set, same size
    assert after == [common, pref, warr, other_co]
    assert [c.kind for c in p.candidates] == ["common", "preferred", "warrant", None]
    assert p.pick_note is not None and cik in p.pick_note


def test_tracking_stocks_stay_ambiguous_and_none_is_called_common(db):
    """S32: tracking stocks (plain tickers, one CIK, one exact name). Still AMBIGUOUS, the candidate set is
    unchanged, no line is labeled common, and the order is the plain ticker order (no tracker favored).
    """
    name = "Tracker Media Corp"
    cik = "0001990006"
    for t in ("TRKA", "TRKB", "TRKC", "TRMA", "TRMK"):
        _insert(db, t, name=name, cik=cik, exchange="Nasdaq")
    before = _pre_s32_candidate_ids(db, name)

    chain = resolve_placements(
        db, [_seg(ProposedPlacement(name=name))], tenant_id=DEFAULT_TENANT_ID
    )
    (p,) = chain.placements
    assert p.status is PlacementStatus.AMBIGUOUS and p.security_id is None
    assert [c.security_id for c in p.candidates] == before  # nothing moved: no common to lead
    assert [c.ticker for c in p.candidates] == ["TRKA", "TRKB", "TRKC", "TRMA", "TRMK"]
    assert {c.kind for c in p.candidates} == {"other"}
    assert p.pick_note is not None and "none is listed first" in p.pick_note


def test_absent_when_no_master_row(db):
    """A name with no master row at all → ABSENT ('suggested, not in your universe'), never guessed onto a
    ticker."""
    _insert(db, "OKLO", name="Oklo Inc.")
    chain = resolve_placements(
        db,
        [_seg(ProposedPlacement(name="Nonexistent Holdings", ticker="ZZZZ"))],
        tenant_id=DEFAULT_TENANT_ID,
    )
    (p,) = chain.placements
    assert p.status is PlacementStatus.ABSENT
    assert p.security_id is None and p.candidates == []


def test_unresolvable_ticker_falls_back_to_exact_name(db):
    """A best-guess ticker that matches NO master row doesn't block resolution — the unique exact NAME match
    still auto-places (the ticker is a key that simply missed, never a veto)."""
    leu = _insert(db, "LEU", name="Centrus Energy Corp.")
    chain = resolve_placements(
        db,
        [_seg(ProposedPlacement(name="Centrus Energy Corp.", ticker="BOGUS"))],
        tenant_id=DEFAULT_TENANT_ID,
    )
    (p,) = chain.placements
    assert p.status is PlacementStatus.PLACED and p.security_id == leu


def test_name_and_ticker_exact_match_different_rows_is_ambiguous(db):
    """The invariant-#11 line: when the exact name and the exact ticker resolve to DIFFERENT master rows, that
    contradiction is not a confident match — it falls to the operator's pick (both rows surfaced), never
    auto-placed (choosing ticker-over-name when they disagree would be a judgment call)."""
    oklo = _insert(db, "OKLO", name="Oklo Inc.")
    smr = _insert(db, "SMR", name="NuScale Power Corporation")
    chain = resolve_placements(
        db,
        [_seg(ProposedPlacement(name="Oklo Inc.", ticker="SMR"))],  # name -> OKLO, ticker -> SMR
        tenant_id=DEFAULT_TENANT_ID,
    )
    (p,) = chain.placements
    assert p.status is PlacementStatus.AMBIGUOUS
    assert p.security_id is None
    assert {c.security_id for c in p.candidates} == {oklo, smr}  # both surfaced for the pick


def test_preserves_segments_and_prose(db):
    """Structure is carried through: the resolved chain keeps every segment (label + descriptor) and each
    placement's segment + prose, whatever its resolution status."""
    _insert(db, "OKLO", name="Oklo Inc.")
    segments = [
        ProposedSegment(
            label="Reactor developers",
            descriptor="catalyst-rich",
            placements=[ProposedPlacement(name="Oklo Inc.", ticker="OKLO", prose="lead SMR dev")],
        ),
        ProposedSegment(
            label="Enrichment & fuel",
            placements=[ProposedPlacement(name="Mystery Fuel Co", prose="HALEU supplier")],
        ),
    ]
    chain = resolve_placements(db, segments, tenant_id=DEFAULT_TENANT_ID)
    assert [(s.label, s.descriptor) for s in chain.segments] == [
        ("Reactor developers", "catalyst-rich"),
        ("Enrichment & fuel", None),
    ]
    by_seg = {p.segment: p for p in chain.placements}
    assert by_seg["Reactor developers"].prose == "lead SMR dev"
    assert by_seg["Enrichment & fuel"].status is PlacementStatus.ABSENT  # not in the master


# --- Slice 4a: the EDGAR-first chain reconciler — the deterministic universe owns completeness ---


def _universe(*, placed=(), verify=()) -> DiscoveredUniverse:
    """Build a DiscoveredUniverse from ``(cik, ticker, name)`` triples; each carries a fresh ``security_id``
    (the discovery layer already resolved it by CIK — the reconciler trusts that, never re-checks the master).
    """
    u = DiscoveredUniverse()
    for cik, ticker, name in placed:
        u.placed[cik] = uuid.uuid4()
        u.filers[cik] = Filer(cik=cik, name=name, ticker=ticker, keywords={"kw"})
    for cik, ticker, name in verify:
        u.verify[cik] = uuid.uuid4()
        u.filers[cik] = Filer(cik=cik, name=name, ticker=ticker, keywords={"kw"})
    return u


def test_discovered_chain_places_matched_by_cik(db):
    """An organizer placement matching a discovered filer (exact ticker) is PLACED / VERIFY by that CIK's id —
    CIK-exact membership, the cleanest #11. Nothing is dropped, so there is no 'Discovered' bucket.
    """
    u = _universe(
        placed=[("0000000001", "OKLO", "Oklo Inc.")],
        verify=[("0000000002", "ALKS", "Alkermes plc")],
    )
    segs = [
        _seg(
            ProposedPlacement(name="Oklo Inc.", ticker="OKLO", prose="reactor dev"),
            ProposedPlacement(name="Alkermes plc", ticker="ALKS", prose="ketamine adjacent"),
            label="Developers",
        )
    ]
    chain = resolve_discovered_chain(db, segs, u)
    by_t = {p.ticker: p for p in chain.placements}
    assert by_t["OKLO"].status is PlacementStatus.PLACED
    assert by_t["OKLO"].security_id == u.placed["0000000001"]
    assert by_t["OKLO"].prose == "reactor dev"  # the organizer's layout prose is carried
    assert by_t["ALKS"].status is PlacementStatus.VERIFY  # single-BROAD stays lower-confidence
    assert by_t["ALKS"].security_id == u.verify["0000000002"]
    # both matched a discovered CIK → "edgar" provenance (display-only; the FE shows no off-universe pill)
    assert by_t["OKLO"].discovery_source == "edgar"
    assert by_t["ALKS"].discovery_source == "edgar"
    assert all(s.label != "Discovered" for s in chain.segments)


def test_placed_name_is_the_bound_master_name_not_the_organizer_echo(db):
    """BIND-THEN-LABEL the NAME (not just the ticker): the organizer's free-text label is non-deterministic
    run-to-run and can be stale/wrong for a renamed CIK — the live AIBT case, where one SEC CIK the organizer
    once called 'Mycotopia Therapies' is now 'AIBOTICS, INC.'. A PLACED row bound to a master row must DISPLAY
    that row's SEC name, NOT the echo — deterministic, current, consistent with the ticker. The organizer's
    LAYOUT prose is still carried; arranging the chain is its job, naming the row is not. (EDGAR-CIK path.)
    """
    cik = "0001763329"
    sid = _insert(db, "AIBT", name="AIBOTICS, INC.", cik=cik)  # the CURRENT master identity
    u = DiscoveredUniverse()
    u.placed[cik] = sid
    u.filers[cik] = Filer(cik=cik, name="AIBOTICS, INC.", ticker="AIBT", keywords={"kw"})
    segs = [
        _seg(
            ProposedPlacement(name="Mycotopia Therapies", ticker="AIBT", prose="psychedelics play"),
            label="Developers",
        )
    ]
    chain = resolve_discovered_chain(db, segs, u, tenant_id=DEFAULT_TENANT_ID)
    p = next(p for p in chain.placements if p.security_id == sid)
    assert p.status is PlacementStatus.PLACED
    assert (
        p.name == "AIBOTICS, INC."
    )  # the BOUND master name, NOT the organizer's stale "Mycotopia Therapies"
    assert (
        p.prose == "psychedelics play"
    )  # the organizer's layout prose is still carried (that IS its job)


def test_off_universe_placed_name_also_binds_to_master(db):
    """The chokepoint covers BOTH resolution paths: a name with no EDGAR CIK resolves via `_resolve_one`
    (off-universe) to a real master row and STILL takes the master name — so NO placed name (either path) rides
    a model token. Empty discovered universe → the organizer name falls to the master resolver by exact ticker.
    """
    sid = _insert(db, "AIBT", name="AIBOTICS, INC.", cik="0001763329")
    segs = [
        _seg(ProposedPlacement(name="Mycotopia Therapies", ticker="AIBT", prose="x"), label="Devs")
    ]
    chain = resolve_discovered_chain(db, segs, DiscoveredUniverse(), tenant_id=DEFAULT_TENANT_ID)
    p = next(p for p in chain.placements if p.security_id == sid)
    assert p.status is PlacementStatus.PLACED
    assert p.discovery_source == "off_universe"  # resolved outside the EDGAR-discovered universe
    assert (
        p.name == "AIBOTICS, INC."
    )  # master name even though it resolved off-universe via _resolve_one


def test_dropped_discovered_cik_surfaces_in_discovered_bucket(db):
    """THE completeness guarantee (per-CIK, not a count heuristic): the organizer arranges only ONE of three
    discovered names; the two it silently drops — a single miss invisible among a plausible many — BOTH reappear
    in 'Discovered' by their CIK, with their tier preserved. No deterministically-found name is ever lost.
    """
    u = _universe(
        placed=[("0000000001", "OKLO", "Oklo Inc."), ("0000000003", "SMR", "NuScale Power")],
        verify=[("0000000002", "ALKS", "Alkermes plc")],
    )
    # organizer emits OKLO only — SMR (placed) and ALKS (verify) are dropped from the layout
    segs = [_seg(ProposedPlacement(name="Oklo Inc.", ticker="OKLO", prose="reactor"), label="Devs")]
    chain = resolve_discovered_chain(db, segs, u)

    placed_ids = {p.security_id for p in chain.placements}
    # every discovered CIK's id is present — none silently lost
    assert u.placed["0000000001"] in placed_ids
    assert u.placed["0000000003"] in placed_ids
    assert u.verify["0000000002"] in placed_ids

    disc = [p for p in chain.placements if p.segment == "Discovered"]
    assert {p.ticker for p in disc} == {"SMR", "ALKS"}  # exactly the two the organizer dropped
    assert {p.status for p in disc} == {PlacementStatus.PLACED, PlacementStatus.VERIFY}  # tier kept
    assert all(
        p.discovery_source == "edgar" for p in disc
    )  # reconciler-appended → edgar by construction
    assert any(s.label == "Discovered" for s in chain.segments)  # the fallback segment exists


def test_unmatched_name_falls_to_master_resolver_and_empty_universe_adds_no_bucket(db):
    """A name EFTS did NOT discover (a tail-sweep / off-universe name) resolves via the existing master resolver
    (PLACED by exact ticker / ABSENT) — not the CIK path. An empty discovery adds no 'Discovered' bucket.

    It also pins ``discovery_source`` as ORTHOGONAL to status: both names match NO discovered CIK, so BOTH carry
    ``"off_universe"`` regardless of how they then resolved — LEU off_universe + PLACED (a real US-tradeable name
    EDGAR's term-search missed, the sweep earning its keep), ZZZZ off_universe + ABSENT (no master row).
    """
    leu = _insert(db, "LEU", name="Centrus Energy Corp.")
    segs = [
        _seg(
            ProposedPlacement(name="Centrus Energy Corp.", ticker="LEU", prose="enrichment"),
            ProposedPlacement(name="Nonexistent Holdings", ticker="ZZZZ", prose="foreign"),
            label="Fuel",
        )
    ]
    chain = resolve_discovered_chain(db, segs, DiscoveredUniverse(), tenant_id=DEFAULT_TENANT_ID)
    by_t = {p.ticker: p for p in chain.placements}
    assert by_t["LEU"].status is PlacementStatus.PLACED and by_t["LEU"].security_id == leu
    assert by_t["ZZZZ"].status is PlacementStatus.ABSENT
    # orthogonal to status: no discovered CIK → "off_universe" on BOTH the PLACED and the ABSENT placement
    assert by_t["LEU"].discovery_source == "off_universe"
    assert by_t["ZZZZ"].discovery_source == "off_universe"
    assert all(s.label != "Discovered" for s in chain.segments)  # nothing discovered -> no bucket


# --- Slice 2: the listing-status gate + identity carry (a real master row, enriched, drives the gate) ---


def _insert_id(
    db,
    ticker,
    *,
    name,
    cik,
    status=None,
    sector=None,
    exchange=None,
    category=None,
    incorporation=None,
    business_city=None,
    business_country=None,
) -> uuid.UUID:
    """Insert a real master row with machine-parsed identity columns set (the gate/carry read THESE)."""
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master "
            "(id, tenant_id, ticker, name, cik, status, sector, exchange, category, "
            "incorporation, business_city, business_country, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                sid,
                DEFAULT_TENANT_ID,
                ticker,
                name,
                cik,
                status,
                sector,
                exchange,
                category,
                incorporation,
                business_city,
                business_country,
                date(2026, 1, 1),
            ),
        )
    db.commit()
    return sid


def _universe_one(cik, sid, *, ticker, name) -> DiscoveredUniverse:
    """A one-name discovered universe whose placed CIK maps to a REAL master id (so get_many finds the row and
    the gate/carry fire — unlike ``_universe``, which fabricates ids)."""
    u = DiscoveredUniverse()
    u.placed[cik] = sid
    u.filers[cik] = Filer(cik=cik, name=name, ticker=ticker, keywords={"kw"})
    return u


def test_inactive_placed_name_is_downgraded_to_a_frictionless_pick(db):
    """The status-gate: a discovered name whose master row reads 'inactive' (no current listing) is NEVER
    auto-placed — it's downgraded to AMBIGUOUS with its OWN row as the single pick (one click re-places it), and
    listing_status rides the placement so the FE shows a hedged flag. Never a silent drop (#9)."""
    sid = _insert_id(db, "DEAD", name="Defunct Reactors Inc.", cik="0000000001", status="inactive")
    u = _universe_one("0000000001", sid, ticker="DEAD", name="Defunct Reactors Inc.")
    segs = [
        _seg(
            ProposedPlacement(name="Defunct Reactors Inc.", ticker="DEAD", prose="x"), label="Devs"
        )
    ]
    (p,) = resolve_discovered_chain(db, segs, u).placements
    assert p.status is PlacementStatus.AMBIGUOUS  # downgraded, never auto-placed
    assert p.security_id is None
    assert p.listing_status == "inactive"  # the hedged flag rides the placement
    assert [c.security_id for c in p.candidates] == [sid]  # its own row = the one-click rescue


def test_active_placed_name_keeps_placed_and_carries_identity(db):
    """An 'active' row stays PLACED and carries sector / exchange / listing_status / category (display-only)."""
    sid = _insert_id(
        db,
        "OKLO",
        name="Oklo Inc.",
        cik="0000000001",
        status="active",
        sector="Electric Services",
        exchange="NYSE",
        category="Large accelerated filer",
    )
    u = _universe_one("0000000001", sid, ticker="OKLO", name="Oklo Inc.")
    segs = [_seg(ProposedPlacement(name="Oklo Inc.", ticker="OKLO", prose="reactor"), label="Devs")]
    (p,) = resolve_discovered_chain(db, segs, u).placements
    assert p.status is PlacementStatus.PLACED and p.security_id == sid
    assert (p.sector, p.exchange, p.listing_status, p.category) == (
        "Electric Services",
        "NYSE",
        "active",
        "Large accelerated filer",  # the filer-category tell rides the placement (display-only)
    )


def test_un_enriched_placed_name_abstains_no_flag_no_gate(db):
    """The honest fallback: a placed name whose row was never enriched (status NULL) keeps listing_status=None —
    no flag, no gate — and stays PLACED."""
    sid = _insert_id(db, "OKLO", name="Oklo Inc.", cik="0000000001")  # no status/sector/exchange
    u = _universe_one("0000000001", sid, ticker="OKLO", name="Oklo Inc.")
    segs = [_seg(ProposedPlacement(name="Oklo Inc.", ticker="OKLO", prose="reactor"), label="Devs")]
    (p,) = resolve_discovered_chain(db, segs, u).placements
    assert p.status is PlacementStatus.PLACED and p.security_id == sid
    assert (p.sector, p.exchange, p.listing_status) == (None, None, None)
    assert p.origin is None  # un-enriched → the origin chip abstains too (renders nothing)


def test_foreign_placed_name_carries_origin_and_stays_placed(db):
    """The origin chip's draft-path seam, on the NIO shape (business country NULL — the measured SEC quirk —
    so the ladder falls back to the city): the placement carries the DERIVED origin ("Shanghai"), and the name
    is still PLACED — origin TAGS, never filters/drops (#9 recall-safety)."""
    sid = _insert_id(
        db,
        "NIO",
        name="NIO Inc.",
        cik="0000000007",
        status="active",
        sector="Motor Vehicles",
        incorporation="Cayman Islands",
        business_city="SHANGHAI",
        business_country=None,
    )
    u = _universe_one("0000000007", sid, ticker="NIO", name="NIO Inc.")
    segs = [_seg(ProposedPlacement(name="NIO Inc.", ticker="NIO", prose="EV maker"), label="EVs")]
    (p,) = resolve_discovered_chain(db, segs, u).placements
    assert p.status is PlacementStatus.PLACED and p.security_id == sid  # tagged, never dropped
    assert p.origin == "Shanghai"  # derived on read from the row's raw ingredients, display-cased


def test_us_placed_name_reads_origin_us(db):
    """The US arm: a business-address US-state abbreviation ("CA" — the SEC's stateOrCountryDescription for
    US entities) derives a quiet "US"."""
    sid = _insert_id(
        db,
        "AAPL",
        name="Apple Inc.",
        cik="0000000008",
        status="active",
        incorporation="CA",
        business_city="Cupertino",
        business_country="CA",
    )
    u = _universe_one("0000000008", sid, ticker="AAPL", name="Apple Inc.")
    segs = [
        _seg(ProposedPlacement(name="Apple Inc.", ticker="AAPL", prose="devices"), label="OEMs")
    ]
    (p,) = resolve_discovered_chain(db, segs, u).placements
    assert p.status is PlacementStatus.PLACED
    assert p.origin == "US"


# --- the prose reroute: the organizer emits NO prose; the single LLM-output door enforces it ---


def test_proposed_from_decomposition_strips_stray_prose_and_warns(caplog):
    """THE Q2 GUARD: the organizer's schema declares no ``prose``, but a model may emit one anyway. The single
    LLM-output door STRIPS it BEFORE validation — the parsed placements read ``prose==""`` (so they flow to
    narration; a carried organizer sentence would skip it and dodge the off_thesis judge) — and NEVER silently
    (#9): a stripped field is wasted output tokens + a prompt not holding, so the count is WARNed.
    """
    import logging

    from workbench.chain_draft import proposed_from_decomposition

    raw = {
        "segments": [
            {
                "label": "reactors",
                "placements": [
                    {"name": "Oklo Inc.", "ticker": "OKLO", "prose": "a stray sentence"},
                    {"name": "NuScale Power", "ticker": "SMR", "prose": "another stray"},
                    {"name": "Centrus Energy", "ticker": "LEU"},  # clean — not counted
                ],
            }
        ]
    }
    with caplog.at_level(logging.WARNING, logger="alphadeck.workbench"):
        segs = proposed_from_decomposition(raw)
    (s,) = segs
    assert [p.prose for p in s.placements] == ["", "", ""]  # stripped pre-validation, none dropped
    assert [p.name for p in s.placements] == ["Oklo Inc.", "NuScale Power", "Centrus Energy"]
    warns = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warns) == 1  # ONE warn for the run, carrying the count
    assert "stripped 2 stray prose field(s)" in warns[0].getMessage()
    assert "wasted" in warns[0].getMessage()  # the money signal, named


def test_proposed_from_decomposition_clean_payload_does_not_warn(caplog):
    """Honest loudness: a schema-conforming (prose-less) payload — the new normal — parses with NO warning;
    the WARN marks the exception (a prompt not holding), never the rule."""
    import logging

    from workbench.chain_draft import proposed_from_decomposition

    raw = {
        "segments": [{"label": "reactors", "placements": [{"name": "Oklo Inc.", "ticker": "OKLO"}]}]
    }
    with caplog.at_level(logging.WARNING, logger="alphadeck.workbench"):
        segs = proposed_from_decomposition(raw)
    assert segs[0].placements[0].prose == ""  # the ProposedPlacement default — narration's input
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []


def test_prose_less_placement_resolves_with_empty_prose(db):
    """The reroute's new NORMAL input, carried end-to-end by the resolver: a prose-less ``ProposedPlacement``
    resolves PLACED with ``prose==""`` — exactly what the orchestrator's empty-prose selection then routes to
    narration. (The resolver's carry-what-given contract is unchanged.)"""
    oklo = _insert(db, "OKLO", name="Oklo Inc.", cik="0001849056")
    chain = resolve_placements(
        db,
        [_seg(ProposedPlacement(name="Oklo Inc.", ticker="OKLO"))],  # no prose — the new normal
        tenant_id=DEFAULT_TENANT_ID,
    )
    (p,) = chain.placements
    assert p.status is PlacementStatus.PLACED and p.security_id == oklo
    assert p.prose == ""  # carried empty — narration authors it downstream


# --- Context / Bench: the draft never writes the operator's silent links ---


def _reserved_label_text(label: str) -> bool:
    return label.strip().casefold() in {"context", "etfs", "bench"}


@pytest.mark.parametrize("proposed", ["ETFs", "etfs", " ETFS "])
def test_a_model_proposed_etfs_segment_is_rerouted_to_discovered_like_context(db, caplog, proposed):
    """ETFs is the operator's funds link (a silent link): the draft never writes it. A model-proposed "ETFs"
    (any case) is not emitted and its names land in Discovered, none dropped, the reroute WARNed."""
    u = _universe(placed=[("0000000091", "QZRA", "Qzra Holdings"), ("0000000092", "QZRB", "Qzrb")])
    segs = [
        _seg(ProposedPlacement(name="Qzra Holdings", ticker="QZRA"), label="Developers"),
        _seg(ProposedPlacement(name="Qzrb", ticker="QZRB"), label=proposed),
    ]
    with caplog.at_level("WARNING", logger="alphadeck.workbench"):
        chain = resolve_discovered_chain(db, segs, u, tenant_id=DEFAULT_TENANT_ID)
    assert [s.label for s in chain.segments] == ["Developers", "Discovered"]
    assert {p.ticker: p.segment for p in chain.placements} == {
        "QZRA": "Developers",
        "QZRB": "Discovered",
    }
    warned = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert any("1 name(s)" in w and "reserved" in w for w in warned)


def test_reserved_segments_are_rerouted_to_discovered_and_no_name_is_dropped(db, caplog):
    """The organizer may propose a segment named Context / Bench (any case). Those links are the operator's
    alone — a name there never counts toward the call — so the draft must never write one: the segment is NOT
    emitted and its names (CIK-matched AND off-universe, resolved or not) land in 'Discovered' instead. Recall
    is sacred (#9): every name is still on the draft, the reroute is WARNed with its count, and the result has
    exactly ONE Discovered segment."""
    leu = _insert(
        db, "LEU", name="Centrus Energy Corp."
    )  # an off-universe name the master resolves
    u = _universe(
        placed=[("0000000001", "OKLO", "Oklo Inc."), ("0000000003", "SMR", "NuScale Power")],
    )
    segs = [
        _seg(ProposedPlacement(name="Oklo Inc.", ticker="OKLO"), label="Context"),
        _seg(
            ProposedPlacement(name="NuScale Power", ticker="SMR"),
            ProposedPlacement(name="Centrus Energy Corp.", ticker="LEU"),
            ProposedPlacement(name="Nonexistent Holdings", ticker="ZZZZ"),
            label=" bench ",
        ),
    ]
    with caplog.at_level("WARNING", logger="alphadeck.workbench"):
        chain = resolve_discovered_chain(db, segs, u, tenant_id=DEFAULT_TENANT_ID)

    assert not [s for s in chain.segments if _reserved_label_text(s.label)]  # never emitted
    assert [s.label for s in chain.segments] == ["Discovered"]  # exactly one Discovered segment
    assert not [p for p in chain.placements if _reserved_label_text(p.segment)]
    assert (
        len(chain.placements) == 4
    )  # all four proposed names survive (the CIK path, off-universe, ABSENT)
    assert {p.segment for p in chain.placements} == {"Discovered"}
    by_t = {p.ticker: p for p in chain.placements}
    assert by_t["OKLO"].security_id == u.placed["0000000001"]
    assert by_t["OKLO"].discovery_source == "edgar"
    assert by_t["SMR"].security_id == u.placed["0000000003"]
    assert by_t["LEU"].security_id == leu and by_t["LEU"].discovery_source == "off_universe"
    assert by_t["ZZZZ"].status is PlacementStatus.ABSENT  # shown-not-placed, but still on the draft
    warned = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert any(
        "4 name(s)" in w and "reserved" in w for w in warned
    )  # never silent: the count is logged


def test_rerouted_names_share_one_discovered_segment_with_the_organizers_and_the_dropped_bucket(db):
    """'Discovered' appears AT MOST ONCE: the organizer's own Discovered segment keeps its place, the rerouted
    Context names join it, and a CIK the organizer dropped altogether joins it too — never a second bucket.
    """
    u = _universe(
        placed=[
            ("0000000001", "OKLO", "Oklo Inc."),
            ("0000000003", "SMR", "NuScale Power"),
            ("0000000004", "LEU", "Centrus Energy Corp."),
        ],
    )
    segs = [
        _seg(ProposedPlacement(name="Oklo Inc.", ticker="OKLO"), label="Developers"),
        _seg(ProposedPlacement(name="NuScale Power", ticker="SMR"), label="Discovered"),
        _seg(ProposedPlacement(name="Centrus Energy Corp.", ticker="LEU"), label="context"),
    ]
    chain = resolve_discovered_chain(db, segs, u, tenant_id=DEFAULT_TENANT_ID)
    assert [s.label for s in chain.segments] == ["Developers", "Discovered"]
    by_t = {p.ticker: p.segment for p in chain.placements}
    assert by_t == {"OKLO": "Developers", "SMR": "Discovered", "LEU": "Discovered"}

    # and when a CIK is ALSO dropped by the organizer, it joins that same single segment
    u2 = _universe(
        placed=[("0000000001", "OKLO", "Oklo Inc."), ("0000000009", "DROP", "Dropped Corp")]
    )
    chain2 = resolve_discovered_chain(
        db,
        [_seg(ProposedPlacement(name="Oklo Inc.", ticker="OKLO"), label="Bench")],
        u2,
        tenant_id=DEFAULT_TENANT_ID,
    )
    assert [s.label for s in chain2.segments] == ["Discovered"]
    assert {p.ticker: p.segment for p in chain2.placements} == {
        "OKLO": "Discovered",
        "DROP": "Discovered",
    }


def test_an_empty_reserved_segment_is_not_emitted_and_adds_no_discovered_bucket(db):
    """A reserved segment with no names has nothing to reroute: it is simply not emitted, and no empty
    'Discovered' segment appears for it."""
    u = _universe(placed=[("0000000001", "OKLO", "Oklo Inc.")])
    segs = [
        _seg(ProposedPlacement(name="Oklo Inc.", ticker="OKLO"), label="Developers"),
        _seg(label="Context"),
        _seg(label="Bench"),
    ]
    chain = resolve_discovered_chain(db, segs, u, tenant_id=DEFAULT_TENANT_ID)
    assert [s.label for s in chain.segments] == ["Developers"]
    assert [p.segment for p in chain.placements] == ["Developers"]
