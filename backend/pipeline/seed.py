"""Seed the demo theses and their facts from committed fixtures (a dev convenience).

Runs on every container start but does nothing unless ``ALPHADECK_SEED_ON_BOOT`` is true. Cards go
into a workspace; platform facts go to the data tenant. Every fixture append is guarded by the
table's natural key, so a second run appends zero fact rows. The guards sit here, not in the shared
``ingest_*`` writers, so a real restatement elsewhere still appends a version.
"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path
from uuid import UUID

import psycopg

from db.bitemporal import fact_exists
from db.change_stamp import mark_changed
from db.session import DEFAULT_TENANT_ID, connect
from domain.enums import CatalystType, Grade
from domain.scopes import DATA_TENANT_ID, FOUNDING_WORKSPACE_ID
from domain.thesis import BasketMember, Catalyst, Evidence, KillCriterion, Thesis
from ingest.cash_burn import ingest_cash_burn
from ingest.catalyst import ingest_catalyst
from ingest.doe import entities as doe_entities
from ingest.doe.client import UsaSpendingClient
from ingest.doe.feed import run_doe_feed
from ingest.edgar.converts import clean_filing_text, ingest_convert_terms, parse_convert_terms
from ingest.edgar.form4 import existing_accessions, ingest_form4
from ingest.prices.eod_loader import ingest_prices, parse_yahoo_chart, stored_bars
from ingest.revenue_mix import ingest_revenue_mix
from ingest.shares import ingest_shares_outstanding
from repositories import thesis_repo
from repositories.thesis_catalyst_repo import theme_entry_id
from securities import master

# Fixed ids -> re-running the seed is idempotent and the curl URL is stable.
HIMS_SECURITY_ID = UUID("11150000-0000-0000-0000-000000000001")
HIMS_THESIS_ID = UUID("11150000-0000-0000-0000-000000000002")
_HIMS_CIK = "0001773751"
_WELLS_ACCESSION = "0001773751-26-000086"
_SEED_DATA = Path(__file__).resolve().parent.parent / "seed_data"

# --- Small-scale nuclear (M4a-ii): a multi-name THEME thesis (no single headline ticker) ---
NUCLEAR_THESIS_ID = UUID("2c1ea400-0000-0000-0000-000000000001")
SMR_ID = UUID("2c1ea400-0000-0000-0000-0000000000a1")
OKLO_ID = UUID("2c1ea400-0000-0000-0000-0000000000a2")
NNE_ID = UUID("2c1ea400-0000-0000-0000-0000000000a3")
LEU_ID = UUID("2c1ea400-0000-0000-0000-0000000000a4")
# V2 W6c: the nuclear theme conviction is a whole-card counting entry on the card's catalyst list; its calendar row
# carries migration 0213's deterministic id, so a boot's list write keeps it (thesis_repo.set_catalysts refuses to
# drop the row of a counting entry)
NUCLEAR_THEME_SOURCE_REF = "https://www.congress.gov/bill/118th-congress/senate-bill/1111"
NUCLEAR_THEME_LABEL = (
    "Structural small-scale-nuclear tailwind — the ADVANCE Act (2024) streamlines NRC "
    "licensing, DOE HALEU / reactor-pilot programs fund the build-out, and AI / datacenter "
    "power demand is surging (operator-ratified theme conviction)"
)
NUCLEAR_THEME_ENTRY_ID = theme_entry_id(NUCLEAR_THESIS_ID, NUCLEAR_THEME_SOURCE_REF)
# (security_id, cik, ticker, company) — the basket members
_NUCLEAR_SECURITIES = [
    (SMR_ID, "0001822966", "SMR", "NuScale Power"),
    (OKLO_ID, "0001849056", "OKLO", "Oklo Inc"),
    (NNE_ID, "0001923891", "NNE", "Nano Nuclear Energy"),
    (LEU_ID, "0001065059", "LEU", "Centrus Energy"),
]


def _ingest_new_bars(conn: psycopg.Connection, security_id: UUID, bars: list[dict]) -> int:
    """Append only the fixture bars whose date is not stored yet; returns the count appended.

    Per-date, so a missing date is still filled. Appended bars move the company's change stamp in
    the same transaction, because the seed writes outside the company write lock.
    """
    stored = stored_bars(conn, security_id)
    appended = ingest_prices(conn, security_id, [b for b in bars if b["d"] not in stored])
    if appended:
        mark_changed(conn, [security_id])
    return appended


def _ingest_form4_once(
    conn: psycopg.Connection, security_id: UUID, filings: list[tuple[str, str]]
) -> int:
    """Ingest each ``(accession, filename)`` Form 4 fixture whose accession is not already stored.

    Returns the count of transaction rows appended; appended rows move the company's change stamp.
    """
    seen = existing_accessions(conn, security_id)
    count = 0
    for accession, fname in filings:
        if accession in seen:
            continue  # quiet: this fixture filing is already stored
        count += ingest_form4(
            conn,
            security_id,
            (_SEED_DATA / "edgar" / fname).read_text(encoding="utf-8"),
            accession,
            # the seed's fixtures are bare documents with no enumeration row, so there is no filing date to
            # thread; it is evidence on a held row only, and these fixtures carry no impossible dates
            filed=None,
        ).appended  # a row with an impossible date would be HELD and PRINT, never stored as a fact
    if count:
        mark_changed(conn, [security_id])
    return count


def _ensure_hims_security(conn: psycopg.Connection) -> UUID:
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO security_master (id, tenant_id, cik, ticker, name, valid_from)
               VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING""",
            (
                HIMS_SECURITY_ID,
                DATA_TENANT_ID,
                _HIMS_CIK,
                "HIMS",
                "Hims & Hers Health",
                date(2026, 1, 1),
            ),
        )
    return HIMS_SECURITY_ID


def _hims_thesis(security_id: UUID, *, workspace: UUID) -> Thesis:
    return Thesis(
        id=HIMS_THESIS_ID,
        tenant_id=workspace,
        name="HIMS — insider conviction (system)",
        narrative=(
            "Director David Wells bought ~$1.2M HIMS open-market off the lows — a high-USD senior "
            "insider buy. Watching for the market to confirm with a volume-backed breakout."
        ),
        ticker="HIMS",
        basket=[
            BasketMember(
                ticker="HIMS",
                role="the name",
                security_id=security_id,
                detail="single-name conviction play",
                signed_off=True,  # the seed's curated names are endorsed (the 0035 reset shape)
            )
        ],
        evidence=[
            Evidence(
                id=UUID("11150000-0000-0000-0000-0000000000e1"),
                kind="FORM 4",
                label="David Wells bought ~$1.17M open-market (code P)",
                ref=_WELLS_ACCESSION,
                date_label="late May",
            )
        ],
        catalysts=[
            Catalyst(
                id=UUID("11150000-0000-0000-0000-0000000000c1"),
                label="Next quarterly earnings",
                kind="earnings",
                when_date=date(2026, 8, 4),
                when_label="~Q2",
            )
        ],
        kill_criteria=[
            KillCriterion(
                id=UUID("11150000-0000-0000-0000-0000000000d1"),
                text="Closes back below the breakout base on rising volume",
            )
        ],
    )


def _persist_thesis(conn: psycopg.Connection, thesis: Thesis) -> None:
    """Upsert + the child-list writers: catalysts / kill criteria are no longer ``upsert`` children
    (the structural wipe-guard — a promote that doesn't carry them cannot wipe them), so the seed
    persists its authored lists through their sole writers."""
    thesis_repo.upsert(conn, thesis)
    tenant = thesis.tenant_id
    thesis_repo.set_catalysts(conn, thesis.id, thesis.catalysts, tenant_id=tenant)
    thesis_repo.set_kill_criteria(conn, thesis.id, thesis.kill_criteria, tenant_id=tenant)


def seed_hims(conn: psycopg.Connection, *, workspace: UUID = DEFAULT_TENANT_ID) -> UUID:
    """Ingest the HIMS fixtures + upsert the HIMS thesis (idempotent — a re-run appends ZERO fact rows;
    see the module docstring). Caller commits. Returns the id."""
    security_id = _ensure_hims_security(conn)
    _ingest_form4_once(conn, security_id, [(_WELLS_ACCESSION, "hims_wells_form4.xml")])
    _ingest_new_bars(
        conn,
        security_id,
        parse_yahoo_chart(
            json.loads((_SEED_DATA / "prices" / "HIMS.yahoo.json").read_text(encoding="utf-8"))
        ),
    )
    thesis = _hims_thesis(security_id, workspace=workspace)
    _persist_thesis(conn, thesis)

    # the real ~$402.5M convertible-notes overhang, parsed deterministically from the committed 8-Ks
    terms = parse_convert_terms(
        clean_filing_text(
            (_SEED_DATA / "edgar" / "hims_converts_8k.htm").read_text(encoding="utf-8")
        ),
        clean_filing_text(
            (_SEED_DATA / "edgar" / "hims_converts_pricing.htm").read_text(encoding="utf-8")
        ),
    )
    converts_accession = "0001193125-26-234847"
    if not fact_exists(  # fact_dilution's natural key is the accession
        conn,
        "fact_dilution",
        security_id=security_id,
        tenant_id=DATA_TENANT_ID,
        accession=converts_accession,
    ):
        ingest_convert_terms(
            conn,
            security_id,
            terms,
            accession=converts_accession,
            shares_outstanding=228_357_303,  # HIMS Q1-26 10-Q
            shares_outstanding_ref="0001773751-26-000076",
        )
    return thesis.id


def _ensure_security(conn: psycopg.Connection, sid: UUID, cik: str, ticker: str, name: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO security_master (id, tenant_id, cik, ticker, name, valid_from)
               VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING""",
            (sid, DATA_TENANT_ID, cik, ticker, name, date(2026, 1, 1)),
        )


def _nuclear_thesis(*, workspace: UUID) -> Thesis:
    return Thesis(
        id=NUCLEAR_THESIS_ID,
        tenant_id=workspace,
        name="Small-scale nuclear (system)",
        narrative=(
            "Sentiment has flipped in younger generations who didn't live through the meltdowns; "
            "clean power matters for the climate; the technology has improved (small-scale modular "
            "reactors vs giant ones); and power demand is surging (AI / high-performance compute). "
            "A multi-name bet on the SMR / advanced-nuclear build-out."
        ),
        ticker=None,  # a theme, not a single name
        basket=[
            BasketMember(
                ticker="SMR",
                role="Most de-risked SMR (NRC-approved design)",
                security_id=SMR_ID,
                detail="the leader",
                signed_off=True,  # the seed's curated names are endorsed (the 0035 reset shape)
            ),
            BasketMember(
                ticker="OKLO",
                role="High-profile microreactor pure-play",
                security_id=OKLO_ID,
                detail="high-beta",
                signed_off=True,  # the seed's curated names are endorsed (the 0035 reset shape)
            ),
            BasketMember(
                ticker="NNE",
                role="Early micro-reactor",
                security_id=NNE_ID,
                detail="speculative",
                signed_off=True,  # the seed's curated names are endorsed (the 0035 reset shape)
            ),
            BasketMember(
                ticker="LEU",
                role="HALEU enrichment — the fuel supplier",
                security_id=LEU_ID,
                detail="picks-and-shovels",
                signed_off=True,  # the seed's curated names are endorsed (the 0035 reset shape)
            ),
        ],
        # V2 W6c: the theme conviction's calendar row (undated, so the catalyst surface never shows it); it counts
        # only through its entry (seed_nuclear_theme_conviction), so a card seeded without it reads as before
        catalysts=[
            Catalyst(id=NUCLEAR_THEME_ENTRY_ID, label=NUCLEAR_THEME_LABEL, kind="theme"),
        ],
        kill_criteria=[
            KillCriterion(
                id=UUID("2c1ea400-0000-0000-0000-0000000000d1"),
                text="A reactor incident or major regulatory setback re-freezes public sentiment",
            ),
            KillCriterion(
                id=UUID("2c1ea400-0000-0000-0000-0000000000d2"),
                text="AI / datacenter power demand stalls, removing the secular tailwind",
            ),
        ],
    )


def seed_nuclear(conn: psycopg.Connection, *, workspace: UUID = DEFAULT_TENANT_ID) -> UUID:
    """Seed the nuclear theme thesis and its price bars; caller commits. Returns the id."""
    for sid, cik, ticker, name in _NUCLEAR_SECURITIES:
        _ensure_security(conn, sid, cik, ticker, name)
        bars = parse_yahoo_chart(
            json.loads((_SEED_DATA / "prices" / f"{ticker}.yahoo.json").read_text(encoding="utf-8"))
        )
        _ingest_new_bars(conn, sid, bars)
    thesis = _nuclear_thesis(workspace=workspace)
    _persist_thesis(conn, thesis)
    return thesis.id


def seed_nuclear_catalyst(conn: psycopg.Connection) -> None:
    """Write one ratified FLIP-grade DOE catalyst under the data tenant, keyed on ``source_ref``.

    Not called by ``main`` (``seed_doe_catalysts`` covers DOE awards); a test entry point.
    """
    source_ref = "https://www.usaspending.gov/award/ASST_NON_DENE0009589_089"
    if fact_exists(
        conn,
        "fact_catalyst",
        security_id=OKLO_ID,
        tenant_id=DATA_TENANT_ID,
        source_ref=source_ref,
    ):
        return
    ingest_catalyst(
        conn,
        OKLO_ID,
        catalyst_type=CatalystType.GOV_FUNDING,
        grade=Grade.FLIP,
        label=(
            "DOE Reactor Pilot Program OTA (DENE0009589) — authorization pathway, "
            "$0 DOE obligation (company-funded)"
        ),
        source="ratified",
        source_ref=source_ref,
        # the date the award was recorded (USAspending ``date_signed``), not its work-period start
        event_date=date(2026, 5, 18),
        horizon_end=date(2029, 7, 1),
        ratified_by="operator",
        tenant_id=DATA_TENANT_ID,
    )


def seed_leu_catalyst(conn: psycopg.Connection) -> None:
    """Write one ratified CORE-grade DOE contract catalyst to the data tenant, keyed on source_ref.

    The horizon is the contract's binding base term; discretionary options are excluded.
    """
    source_ref = "https://www.usaspending.gov/award/CONT_AWD_89243223CNE000030_8900_-NONE-_-NONE-"
    if fact_exists(
        conn,
        "fact_catalyst",
        security_id=LEU_ID,
        tenant_id=DATA_TENANT_ID,
        source_ref=source_ref,
    ):
        return
    ingest_catalyst(
        conn,
        LEU_ID,
        catalyst_type=CatalystType.GOV_FUNDING,
        grade=Grade.CORE,
        label=(
            "DOE HALEU production contract (89243223CNE000030) — ~$317M obligated, "
            "base term through 2026-06-30 (options to 2028 at DOE discretion, excluded)"
        ),
        source="ratified",
        source_ref=source_ref,
        event_date=date(2022, 11, 30),
        horizon_end=date(2026, 6, 30),
        ratified_by="operator",
        tenant_id=DATA_TENANT_ID,
    )


def seed_nuclear_theme_conviction(
    conn: psycopg.Connection, *, workspace: UUID = DEFAULT_TENANT_ID
) -> None:
    """Write the theme conviction as a whole-card counting FLIP entry on the card's catalyst list.

    A direct insert with no entry time, because the sole writer stamps the database's now and
    cannot make this shape; ``test_thesis_catalyst_writers.py`` allows it by name. Keyed on its
    deterministic entry id, so a re-run appends nothing.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM fact_thesis_catalyst WHERE tenant_id = %s AND thesis_id = %s AND entry_id = %s",
            (workspace, NUCLEAR_THESIS_ID, NUCLEAR_THEME_ENTRY_ID),
        )
        if cur.fetchone() is not None:
            return
        cur.execute(
            """INSERT INTO fact_thesis_catalyst
                   (tenant_id, thesis_id, entry_id, counts, security_ids, grade, label, citation,
                    relevant_until, source, entered_at, entered_by, valid_from)
               VALUES (%s, %s, %s, true, '{}', 'flip', %s, %s, %s, 'ratified', NULL, NULL, %s)""",
            (
                workspace,
                NUCLEAR_THESIS_ID,
                NUCLEAR_THEME_ENTRY_ID,
                NUCLEAR_THEME_LABEL,
                NUCLEAR_THEME_SOURCE_REF,
                date(2027, 1, 15),  # ~12-month operator horizon (live at the 2026-06-05 demo asof)
                date(2026, 1, 15),
            ),
        )


def seed_doe_catalysts(conn: psycopg.Connection) -> list:
    """Run the DOE/USAspending feed offline on committed fixtures; caller commits.

    ``skip_stored=True`` keeps the replay idempotent: a stored award is returned, not re-appended.
    """
    client = UsaSpendingClient(cache_dir=_SEED_DATA / "doe", allow_live=False)
    ids = master.ids_for_tickers(conn, doe_entities.curated_tickers())
    return run_doe_feed(conn, client, ids.get, skip_stored=True)


# --- UNH (M4a-iii): the May-2025 CEO-led open-market insider cluster — a CORE core_entry ---
UNH_SECURITY_ID = UUID("c0ffee00-0000-0000-0000-000000000001")
UNH_THESIS_ID = UUID("c0ffee00-0000-0000-0000-000000000002")
_UNH_CIK = "0000731766"
# the five real open-market BUY Form 4s (mid-May 2025, ~$31.6M total) — the parse oracle
_UNH_FORM4S = [
    ("0000731766-25-000145", "unh_hemsley_form4.xml"),  # CEO Stephen Hemsley ~$25.0M
    ("0000731766-25-000146", "unh_rex_form4.xml"),  # President/CFO John Rex ~$5.0M
    ("0000731766-25-000142", "unh_flynn_form4.xml"),  # director Timothy Flynn
    ("0000731766-25-000141", "unh_gil_form4.xml"),  # director Kristen Gil
    ("0000731766-25-000140", "unh_noseworthy_form4.xml"),  # director John Noseworthy
]


def _unh_thesis(*, workspace: UUID) -> Thesis:
    return Thesis(
        id=UNH_THESIS_ID,
        tenant_id=workspace,
        name="UNH — insider cluster (system)",
        narrative=(
            "After the selloff cut UnitedHealth ~46%, the board brought Stephen Hemsley back as CEO — "
            "and in a single week (mid-May 2025) he, the CFO, and three directors bought ~$31.6M of "
            "stock open-market. The strongest insider tell: senior management buying its own "
            "beaten-down stock in size. Conviction the franchise is mispriced — wait for the market to "
            "confirm the bottom before sizing up."
        ),
        ticker="UNH",
        basket=[
            BasketMember(
                ticker="UNH",
                role="the name",
                security_id=UNH_SECURITY_ID,
                detail="mega-cap insider-cluster conviction play",
                signed_off=True,  # the seed's curated names are endorsed (the 0035 reset shape)
            )
        ],
        evidence=[
            Evidence(
                id=UUID("c0ffee00-0000-0000-0000-0000000000e1"),
                kind="FORM 4",
                label="CEO Hemsley + CFO Rex + 3 directors bought $31.6M open-market (code P)",
                ref="0000731766-25-000145",
                date_label="mid-May 2025",
            )
        ],
        kill_criteria=[
            KillCriterion(
                id=UUID("c0ffee00-0000-0000-0000-0000000000d1"),
                text="The regulatory / DOJ overhang that drove the selloff materially worsens",
            ),
            KillCriterion(
                id=UUID("c0ffee00-0000-0000-0000-0000000000d2"),
                text="The insiders begin selling back the cluster",
            ),
        ],
    )


def seed_unh(conn: psycopg.Connection, *, workspace: UUID = DEFAULT_TENANT_ID) -> UUID:
    """Seed the insider-cluster thesis, its Form 4s and bars; caller commits. Returns the id."""
    _ensure_security(conn, UNH_SECURITY_ID, _UNH_CIK, "UNH", "UnitedHealth Group")
    _ingest_form4_once(conn, UNH_SECURITY_ID, _UNH_FORM4S)
    _ingest_new_bars(
        conn,
        UNH_SECURITY_ID,
        parse_yahoo_chart(
            json.loads((_SEED_DATA / "prices" / "UNH.yahoo.json").read_text(encoding="utf-8"))
        ),
    )
    thesis = _unh_thesis(workspace=workspace)
    _persist_thesis(conn, thesis)
    return thesis.id


# EDGAR provenance for the nuclear Workbench scoring facts — operator-ratified 2026-06 against the filings
# (the source_ref + the fact's natural identity). 10-K -> revenue-mix (purity); 10-Q -> shares + cash/burn.
_LEU_10Q = "https://www.sec.gov/Archives/edgar/data/1065059/000162828026030891/leu-20260331.htm"
_LEU_10K = "https://www.sec.gov/Archives/edgar/data/1065059/000162828026007117/leu-20251231.htm"
_SMR_10Q = "https://www.sec.gov/Archives/edgar/data/1822966/000182296626000054/smr-20260331.htm"
_SMR_10K = "https://www.sec.gov/Archives/edgar/data/1822966/000182296626000018/smr-20251231.htm"
_OKLO_10Q = "https://www.sec.gov/Archives/edgar/data/1849056/000162828026034095/oklo-20260331.htm"
_OKLO_10K = "https://www.sec.gov/Archives/edgar/data/1849056/000162828026018698/oklo-20251231.htm"
_NNE_10Q = "https://www.sec.gov/Archives/edgar/data/1923891/000149315226023071/form10-q.htm"
_NNE_10K = "https://www.sec.gov/Archives/edgar/data/1923891/000149315225028285/form10-k.htm"


def seed_nuclear_revenue_mix(
    conn: psycopg.Connection, *, workspace: UUID = DEFAULT_TENANT_ID
) -> None:
    """Ratified exposure-purity facts for the nuclear basket (the Workbench purity meter).

    ``source`` names the basis: ``10-k-segment`` is a revenue-segment percent,
    ``10-k-business-description`` a pure-play read of the business section.
    """
    rows = [
        (
            LEU_ID,
            "enrichment",
            77,
            "10-k-segment",
            _LEU_10K,
            date(2025, 12, 31),
            "LEU (enrichment) segment $346.2M of $448.7M total revenue, FY2025 (~77%).",
        ),
        (
            SMR_ID,
            "nuclear",
            100,
            "10-k-segment",
            _SMR_10K,
            date(2025, 12, 31),
            "Single reportable segment; 100% of $31.5M FY2025 revenue is SMR nuclear technology/services "
            "(revenue-backed).",
        ),
        (
            OKLO_ID,
            "nuclear",
            100,
            "10-k-business-description",
            _OKLO_10K,
            date(2025, 12, 31),
            "100% advanced-fission pure-play (Aurora powerhouses + fuel recycling); business-description basis, "
            "pre-revenue ($0 FY2025 revenue).",
        ),
        (
            NNE_ID,
            "nuclear",
            100,
            "10-k-business-description",
            _NNE_10K,
            date(2025, 9, 30),
            "100% advanced-nuclear / micro-reactor pure-play (KRONOS MMR); business-description basis, "
            "pre-commercial-revenue (trivial historical consulting/lease income).",
        ),
    ]
    for sid, seg, pct, source, ref, event_date, note in rows:
        # fact_revenue_mix's natural key is source_ref (the 10-K segment) — a stored fixture is a no-op
        if fact_exists(
            conn, "fact_revenue_mix", security_id=sid, tenant_id=workspace, source_ref=ref
        ):
            continue  # quiet: this 10-K fixture is already stored
        ingest_revenue_mix(
            conn,
            sid,
            segment_label=seg,
            mix_pct=pct,
            source=source,
            source_ref=ref,
            event_date=event_date,
            note=note,
            ratified_by="operator",
            tenant_id=workspace,
        )


def seed_nuclear_shares(conn: psycopg.Connection) -> None:
    """Operator-ratified shares-outstanding facts (the Workbench market-cap basis) — latest 10-Q covers. Platform
    data (V2, ``domain.scopes``): written under the DATA tenant, whatever workspace holds the demo cards.
    """
    rows = [
        (
            LEU_ID,
            19_672_794,
            _LEU_10Q,
            date(2026, 5, 1),
            "Total economic = Class A 18,953,594 + Class B 719,200 (Class B is economic common, par "
            "$0.10; the A/B split is voting, not economics), as of 2026-05-01.",
        ),
        (
            SMR_ID,
            365_481_156,
            _SMR_10Q,
            date(2026, 4, 30),
            "Total economic = Class A 346,105,785 + Class B 19,375,371 (Up-C), as of 2026-04-30.",
        ),
        (
            OKLO_ID,
            173_990_987,
            _OKLO_10Q,
            date(2026, 5, 7),
            "Single common class as of 2026-05-07.",
        ),
        (NNE_ID, 52_083_294, _NNE_10Q, date(2026, 5, 12), "Common stock as of 2026-05-12."),
    ]
    for sid, shares, ref, event_date, note in rows:
        # natural key = source_ref (the 10-Q cover) — a stored fixture is a no-op
        if fact_exists(
            conn,
            "fact_shares_outstanding",
            security_id=sid,
            tenant_id=DATA_TENANT_ID,
            source_ref=ref,
        ):
            continue  # quiet: this share-count fixture is already stored
        ingest_shares_outstanding(
            conn,
            sid,
            shares=shares,
            source="10-q-cover",
            source_ref=ref,
            event_date=event_date,
            note=note,
            ratified_by="operator",
            tenant_id=DATA_TENANT_ID,
        )


def seed_nuclear_cash_burn(conn: psycopg.Connection) -> None:
    """Ratified cash and quarterly-burn facts (the Workbench runway basis), under the data tenant.

    ``cash_usd`` is cash and equivalents plus all marketable securities, current and noncurrent.
    """
    rows = [
        (
            LEU_ID,
            1_868_200_000,
            35_100_000,
            _LEU_10Q,
            "Cash+equiv $1,868.2M (no marketable securities reported); operating cash use -$35.1M, Q1 2026.",
        ),
        (
            SMR_ID,
            1_008_763_000,
            50_483_000,
            _SMR_10Q,
            "Cash+equiv $341.1M + short-term investments $549.0M + noncurrent investments $118.6M = $1,008.8M "
            "(all marketable/Treasuries). Recurring burn = reported Q1'26 operating cash use -$314.678M less the "
            "-$264.195M ENTRA1 Milestone Contribution settlement tranche (a $507.4M strategic-partner obligation "
            "under the Partnership Milestones Agreement, recognized as FY2025 G&A, paid to ENTRA1 in tranches).",
        ),
        (
            OKLO_ID,
            2_536_898_000,
            17_867_000,
            _OKLO_10Q,
            "Cash+equiv $1,594.1M + marketable debt securities $942.8M (current $614.5M + noncurrent $328.3M) = "
            "$2,536.9M; operating cash use -$17.9M, Q1 2026.",
        ),
        (
            NNE_ID,
            568_895_558,
            5_264_361,
            _NNE_10Q,
            "Cash+equiv $197.7M + short-term investments $371.0M + marketable securities $0.22M = $568.9M; "
            "operating burn ~$5.26M, DERIVED as Q2 FY2026 (six-month YTD operating cash use $9.254M - Q1 $3.990M; "
            "the 10-Q discloses only a six-month cash-flow column).",
        ),
    ]
    for sid, cash, burn, ref, note in rows:
        # natural key = source_ref (the 10-Q) — a stored fixture is a no-op
        if fact_exists(
            conn, "fact_cash_burn", security_id=sid, tenant_id=DATA_TENANT_ID, source_ref=ref
        ):
            continue  # quiet: this cash fixture is already stored
        ingest_cash_burn(
            conn,
            sid,
            cash_usd=cash,
            quarterly_burn_usd=burn,
            source="10-q",
            source_ref=ref,
            event_date=date(2026, 3, 31),
            note=note,
            ratified_by="operator",
            tenant_id=DATA_TENANT_ID,
        )


SEED_ON_BOOT_ENV = "ALPHADECK_SEED_ON_BOOT"


def seed_on_boot() -> bool:
    """Is the boot seed on? ``ALPHADECK_SEED_ON_BOOT`` true (``1`` / ``true`` / ``yes`` / ``on``). The backend image
    runs this module on EVERY container start; the dev overlay turns it on, the prod default leaves it off (the
    demo cards are a dev convenience, not the operator's workspace)."""
    return os.environ.get(SEED_ON_BOOT_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def main(*, workspace: UUID = FOUNDING_WORKSPACE_ID) -> None:
    """Seed the demo cards into ``workspace`` (the founding workspace, ``...0002``) and their DATA facts (the
    feed's, plus the share counts, cash/burn and company catalysts: platform data since V2) into the data
    tenant. A no-op (exit 0) unless ``ALPHADECK_SEED_ON_BOOT`` is true."""
    if not seed_on_boot():
        print(f"seed skipped: {SEED_ON_BOOT_ENV} is not true")
        return
    conn = connect()
    try:
        hims_id = seed_hims(conn, workspace=workspace)
        nuclear_id = seed_nuclear(conn, workspace=workspace)
        seed_doe_catalysts(
            conn
        )  # the DOE/USASpending automated feed -> OKLO starter + LEU core_entry (feed rows: DATA)
        seed_nuclear_theme_conviction(
            conn, workspace=workspace
        )  # M5b -> SMR theme-armed starter (NNE stays watch: momentum-only)
        seed_nuclear_revenue_mix(
            conn, workspace=workspace
        )  # Workbench purity facts (ratified, real 10-K)
        seed_nuclear_shares(conn)  # Workbench market-cap basis (real 10-Q covers; DATA)
        seed_nuclear_cash_burn(conn)  # Workbench runway basis (real 10-Q; DATA)
        unh_id = seed_unh(conn, workspace=workspace)
        conn.commit()
        print(f"seeded HIMS thesis:    {hims_id}")
        print(f"seeded nuclear thesis: {nuclear_id}")
        print(f"seeded UNH thesis:     {unh_id}")
        print(f'try: curl "http://127.0.0.1:8000/theses/{hims_id}/call?asof=2026-06-01"')
    finally:
        conn.close()


if __name__ == "__main__":
    main()
