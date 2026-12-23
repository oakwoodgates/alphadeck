"""Pure unit tests for the 10-Year Thesis Gardener Engine (`backend/gardener/`).

Zero database connections and zero network requests: verifies deterministic lifecycle
detection (8-K 1.03 bankruptcy, 8-K 2.01/5.01 merger close, Form 25 warrant suppression,
Form 15 active-ticker suppression), 10-K Item 1 mention-drop detection, new-entrant
matching with card-wide & per-link terms, SPAC/Fund radar wrapping, and Invariant #7
(zero LLM / zero Slack notify imports).
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest

from domain.enums import TermTier
from domain.thesis import TermSetEntry
from gardener import detectors as det_mod
from gardener import gaps
from gardener.detectors import (
    EVENT_BANKRUPTCY_8K,
    EVENT_DELISTING_FORM25,
    EVENT_DEREGISTRATION_FORM15,
    EVENT_MERGER_CLOSE_8K,
    ProfileSnapshot,
    ScopedTerm,
    detect_lifecycle_events,
    detect_mention_drop,
    detect_new_entrants_from_profiles,
    detect_radar_matches,
)
from ingest import CacheMiss
from pipeline import gardener as gardener_cli
from radar.fund_match import CardInput, CompanyRef
from radar.fund_stage import FundLaunch, FundStage
from radar.repo import SpacMatch

# ---------------------------------------------------------------------------
# Lifecycle detector tests
# ---------------------------------------------------------------------------


def test_detect_lifecycle_events_bankruptcy_merger_form25_and_form15() -> None:
    subs = {
        "cik": "0001800001",
        "tickers": [],  # no active ticker listed by EDGAR
        "filings": {
            "recent": {
                "form": ["15-12G", "25-NSE", "25-NSE", "8-K", "8-K"],
                "accessionNumber": [
                    "0001800001-26-000050",
                    "0001800001-26-000040",
                    "0001800001-26-000030",
                    "0001800001-26-000020",
                    "0001800001-26-000010",
                ],
                "primaryDocument": [
                    "f15.htm",
                    "f25_common.xml",
                    "f25_warrants.xml",
                    "f8k_merger.htm",
                    "f8k_ch11.htm",
                ],
                "filingDate": [
                    "2026-05-15",
                    "2026-05-05",
                    "2026-04-01",
                    "2026-05-01",
                    "2026-03-10",
                ],
                "items": ["", "", "", "2.01,5.01", "1.03"],
                "acceptanceDateTime": [
                    "2026-05-15T16:00:00.000Z",
                    "2026-05-05T15:00:00.000Z",
                    "2026-04-01T15:00:00.000Z",
                    "2026-05-01T14:00:00.000Z",
                    "2026-03-10T13:00:00.000Z",
                ],
            }
        },
    }

    # Suppress the warrant Form 25 (`...000030`) while keeping the common-stock Form 25 (`...000040`).
    events = detect_lifecycle_events(
        subs,
        form25_is_other=lambda accn: accn == "0001800001-26-000030",
    )
    kinds = {e.event_kind: e.accession for e in events}
    assert kinds == {
        EVENT_DEREGISTRATION_FORM15: "0001800001-26-000050",
        EVENT_DELISTING_FORM25: "0001800001-26-000040",
        EVENT_MERGER_CLOSE_8K: "0001800001-26-000020",
        EVENT_BANKRUPTCY_8K: "0001800001-26-000010",
    }
    assert all(e.accession != "0001800001-26-000030" for e in events)


def test_detect_lifecycle_events_suppresses_active_ticker_form15_and_acquirer_201() -> None:
    subs_active = {
        "cik": "0001800002",
        "tickers": ["ACME"],  # still actively listed on EDGAR
        "filings": {
            "recent": {
                "form": ["15-12G", "8-K", "25-NSE"],
                "accessionNumber": [
                    "0001800002-26-000003",
                    "0001800002-26-000002",
                    "0001800002-26-000001",
                ],
                "primaryDocument": ["f15.htm", "f8k.htm", "f25_warrants.xml"],
                "filingDate": ["2026-04-20", "2026-04-10", "2026-04-01"],
                "items": ["", "2.01", ""],  # 2.01 alone on an active company = asset acquisition
                "acceptanceDateTime": ["", "", ""],
            }
        },
    }

    events = detect_lifecycle_events(
        subs_active,
        form25_is_other=lambda _accn: True,  # warrant Form 25
    )
    assert events == []


def test_detect_lifecycle_events_skips_form25_checker_outside_since_window() -> None:
    checked: list[str] = []
    subs = {
        "cik": "0000320193",
        "tickers": ["AAPL"],
        "filings": {
            "recent": {
                "form": ["25-NSE"],
                "accessionNumber": ["0001354457-19-000001"],
                "primaryDocument": ["primary_doc.xml"],
                "filingDate": ["2019-05-01"],
                "items": [""],
                "acceptanceDateTime": [""],
            }
        },
    }

    def _check(accn: str) -> bool:
        checked.append(accn)
        return False

    events = detect_lifecycle_events(subs, form25_is_other=_check, since=date(2026, 1, 1))
    assert events == []
    assert checked == []


# ---------------------------------------------------------------------------
# Mention-drop detector tests
# ---------------------------------------------------------------------------


def test_detect_mention_drop_flags_only_when_prior_hit_drops_to_zero() -> None:
    prior = (
        "Item 1. Business We develop HBM testing equipment and psilocybin clinical programs "
        "for commercial manufacturing partners."
    )
    current_dropped = (
        "Item 1. Business Following our strategic restructuring, we operate exclusively as "
        "a regional commercial real estate brokerage."
    )
    current_still_present = (
        "Item 1. Business Our flagship HBM testing systems remain our core product line."
    )

    drop = detect_mention_drop(prior, current_dropped, ["psilocybin", "HBM"])
    assert drop is not None
    assert drop.prior_matched_terms == ("HBM", "psilocybin")
    assert drop.prior_total_hits == 2
    assert drop.current_total_hits == 0

    assert detect_mention_drop(prior, current_still_present, ["psilocybin", "HBM"]) is None
    # No prior hits -> never fabricate a drop.
    assert detect_mention_drop(current_dropped, current_dropped, ["psilocybin"]) is None
    # Acronym case sensitivity: lowercase "hbm" does not count as HBM.
    assert (
        detect_mention_drop("Item 1. Business hbm lowercase only.", current_dropped, ["HBM"])
        is None
    )


def test_write_mention_drop_alert_persists_detected_date(monkeypatch) -> None:
    from gardener.detectors import MentionDropSignal

    captured: list[dict] = []

    def _capture(_conn, *, alert, **_kw):
        captured.append(dict(alert))
        return True

    monkeypatch.setattr(gardener_cli.candidate_repo, "set_mention_drop", _capture)
    gardener_cli._write_mention_drop_alert(
        None,
        thesis_id=uuid4(),
        tenant_id=uuid4(),
        security_id=uuid4(),
        drop=MentionDropSignal(
            prior_matched_terms=("psilocybin",),
            prior_total_hits=3,
            current_total_hits=0,
        ),
        detected_date=date(2026, 11, 30),
    )
    assert len(captured) == 1
    assert captured[0]["detected_date"] == "2026-11-30"
    assert captured[0]["prior_matched_terms"] == ["psilocybin"]


def test_upsert_inbox_radar_reports_no_write_for_unresolved_security() -> None:
    from gardener.detectors import RadarInboxSignal

    sig = RadarInboxSignal(
        thesis_id=uuid4(),
        source="spac_radar",
        badge="SPAC DA",
        triage_tier=2,
        proposed_segment=None,
        security_id=None,
        cik="0009199009",
        title="Unresolved Acquisition Corp",
        matched_terms=("quantum lattice",),
        filed=date(2026, 5, 1),
        accession="000919-26-000999",
        source_ref="https://sec.gov/x",
    )
    # conn is never touched for an unresolved security (invariant #11).
    assert (
        gardener_cli._upsert_inbox_radar(None, thesis_id=uuid4(), tenant_id=uuid4(), signal=sig)
        is False
    )


def test_record_lifecycle_fact_goes_through_the_scope_checked_writer(monkeypatch) -> None:
    from domain.scopes import DATA_TENANT_ID
    from gardener.detectors import LifecycleSignal

    seen: list[dict] = []

    def _record(_conn, **kw):
        seen.append(kw)
        return None

    monkeypatch.setattr(gardener_cli.corpus_repo, "record_lifecycle_event", _record)
    sig = LifecycleSignal(
        event_kind=EVENT_DELISTING_FORM25,
        form="25-NSE",
        accession="0009100001-26-000010",
        filed=date(2026, 5, 1),
        accepted_at=None,
        source_ref="https://sec.gov/f25",
        cik="0009100001",
        detail="Form 25",
    )
    assert gardener_cli._record_lifecycle_fact(None, uuid4(), sig) is False
    assert seen and seen[0]["tenant_id"] == DATA_TENANT_ID
    assert seen[0]["detail"] == "Form 25"


# ---------------------------------------------------------------------------
# New entrants detector tests
# ---------------------------------------------------------------------------


def test_detect_new_entrants_preserves_link_segments_and_skips_existing() -> None:
    existing_sid = uuid4()
    new_10k_sid = uuid4()
    new_ipo_sid = uuid4()
    unrelated_sid = uuid4()

    profiles = [
        ProfileSnapshot(
            security_id=existing_sid,
            cik="0000000001",
            form="10-K",
            filing_accession="acc-existing",
            filing_date=date(2026, 3, 1),
            source_url="https://sec.gov/existing",
            item1_text="We produce psilocybin therapies.",
        ),
        ProfileSnapshot(
            security_id=new_10k_sid,
            cik="0000000002",
            form="10-K",
            filing_accession="acc-new-10k",
            filing_date=date(2026, 3, 2),
            source_url="https://sec.gov/new10k",
            item1_text=(
                "We operate specialty ketamine clinic networks and supply GMP psilocybin "
                "active pharmaceutical ingredients across North America."
            ),
        ),
        ProfileSnapshot(
            security_id=new_ipo_sid,
            cik="0000000003",
            form="S-1",
            filing_accession="acc-new-s1",
            filing_date=date(2026, 3, 3),
            source_url="https://sec.gov/news1",
            item1_text="Our novel ibogaine analog targets neuroplasticity disorders.",
        ),
        ProfileSnapshot(
            security_id=unrelated_sid,
            cik="0000000004",
            form="10-K",
            filing_accession="acc-unrelated",
            filing_date=date(2026, 3, 3),
            source_url="https://sec.gov/unrelated",
            item1_text="We bake sourdough bread and pastries.",
        ),
    ]

    terms = [
        ScopedTerm(term="psilocybin", scope_segment=None),  # card-wide umbrella
        ScopedTerm(term="ketamine clinic", scope_segment="Care Delivery Clinics"),
        ScopedTerm(term="ibogaine", scope_segment="Drug Developers"),
    ]

    entrants = detect_new_entrants_from_profiles(profiles, terms, existing_sids={existing_sid})
    assert [e.security_id for e in entrants] == [new_10k_sid, new_ipo_sid]

    first = entrants[0]
    assert first.triage_tier == 1
    assert first.badge == "New entrant / pivot"
    assert first.matched_terms == ("ketamine clinic", "psilocybin")
    assert first.matched_segments == ("Care Delivery Clinics",)
    assert "ketamine clinic" in first.excerpt

    second = entrants[1]
    assert second.triage_tier == 2
    assert second.badge == "New IPO"
    assert second.matched_terms == ("ibogaine",)
    assert second.matched_segments == ("Drug Developers",)


def test_detect_new_entrants_classifies_s1a_and_f1a_as_new_ipo() -> None:
    s1a_sid = uuid4()
    f1a_sid = uuid4()
    profiles = [
        ProfileSnapshot(
            security_id=s1a_sid,
            cik="0009000001",
            form="S-1/A",
            filing_accession="acc-s1a",
            filing_date=date(2026, 3, 4),
            source_url="https://sec.gov/s1a",
            item1_text="We manufacture photonic wafer switches for test networks.",
        ),
        ProfileSnapshot(
            security_id=f1a_sid,
            cik="0009000002",
            form="F-1/A",
            filing_accession="acc-f1a",
            filing_date=date(2026, 3, 5),
            source_url="https://sec.gov/f1a",
            item1_text="Our photonic wafer foundry serves international buyers.",
        ),
    ]
    entrants = detect_new_entrants_from_profiles(
        profiles, [ScopedTerm(term="photonic wafer", scope_segment="Core")], existing_sids=set()
    )
    assert len(entrants) == 2
    for ent in entrants:
        assert ent.triage_tier == 2
        assert ent.badge == "New IPO"


# ---------------------------------------------------------------------------
# Radar match wrapper tests
# ---------------------------------------------------------------------------


def test_detect_radar_matches_wraps_fund_and_spac_quietly() -> None:
    thesis_id = uuid4()
    other_thesis = uuid4()
    spac_sid = uuid4()
    etf_sid = uuid4()

    card = CardInput(
        thesis_id=str(thesis_id),
        name="Grid Power",
        term_set=[TermSetEntry(term="nuclear power", tier=TermTier.SIGNAL)],
        companies=[CompanyRef(ticker="OKLO", name="Oklo Inc", link="Reactors")],
    )
    launches = [
        FundLaunch(
            key="S0001",
            series_id="S0001",
            name="Apex Nuclear Power Infrastructure ETF",
            trust="Apex ETF Trust",
            accession="000111-26-000001",
            form="485APOS",
            public_date=date(2026, 3, 5),
            private_to_public=False,
            stage=FundStage(filed=date(2026, 3, 5)),
            symbols=("NUKX",),
            source_ref="https://sec.gov/fund1",
        )
    ]
    spacs = [
        SpacMatch(
            thesis_id=thesis_id,
            cik="0001999001",
            accession="000222-26-000001",
            matched_signal=["nuclear power"],
            matched_broad=[],
            truncated=False,
            source_ref="https://sec.gov/spac1",
            filed=date(2026, 3, 6),
        ),
        SpacMatch(
            thesis_id=other_thesis,
            cik="0001999002",
            accession="000222-26-000002",
            matched_signal=["nuclear power"],
            matched_broad=[],
            truncated=False,
            source_ref="https://sec.gov/spac2",
            filed=date(2026, 3, 6),
        ),
    ]

    signals = detect_radar_matches(
        thesis_id=thesis_id,
        card_input=card,
        fund_launches=launches,
        spac_matches=spacs,
        sid_by_cik={"0001999001": spac_sid},
        sid_by_symbol={"NUKX": etf_sid},
    )
    assert len(signals) == 2
    by_source = {s.source: s for s in signals}
    assert by_source["fund_radar"].proposed_segment == "ETFs"
    assert by_source["fund_radar"].security_id == etf_sid
    assert by_source["fund_radar"].badge == "New ETF launch"
    assert by_source["spac_radar"].security_id == spac_sid
    assert by_source["spac_radar"].badge == "SPAC DA"


def test_gardener_cli_dry_run_default_and_invariant_guards() -> None:
    args = gardener_cli.build_parser().parse_args([])
    assert args.apply is False
    assert args.no_live is False
    assert args.thesis is None

    gardener_root = Path(det_mod.__file__).parent
    for py_file in list(gardener_root.glob("*.py")) + [Path(gardener_cli.__file__)]:
        src = py_file.read_text(encoding="utf-8")
        assert "date.today()" not in src
        assert "from llm" not in src and "import llm" not in src
        assert "from notify" not in src and "import notify" not in src


# ---------------------------------------------------------------------------
# DB-backed Gardener integration & regression tests
# ---------------------------------------------------------------------------


def _seed_workspace_and_security(
    db,
    *,
    ticker: str,
    cik: str | None = None,
    name: str | None = "Synthetic Co",
    kind: str = "equity",
):
    from domain.scopes import DATA_TENANT_ID

    sid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, name, instrument_kind, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s, '2025-01-01')",
            (sid, DATA_TENANT_ID, ticker, cik, name, kind),
        )
    return sid


def _insert_profile(
    db,
    *,
    security_id,
    cik: str,
    form: str,
    accession: str,
    filing_date: date,
    item1_text: str,
    extract_status: str = "ok",
    extracted_at: str | None = None,
) -> None:
    from domain.scopes import DATA_TENANT_ID

    with db.cursor() as cur:
        if extracted_at is not None:
            cur.execute(
                """
                INSERT INTO security_business_profile (
                    tenant_id, security_id, cik, form, filing_accession, filing_date,
                    source_url, item1_text, extract_status, extracted_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::timestamptz)
                """,
                (
                    DATA_TENANT_ID,
                    security_id,
                    cik,
                    form,
                    accession,
                    filing_date,
                    f"https://sec.gov/{accession}",
                    item1_text,
                    extract_status,
                    extracted_at,
                ),
            )
        else:
            cur.execute(
                """
                INSERT INTO security_business_profile (
                    tenant_id, security_id, cik, form, filing_accession, filing_date,
                    source_url, item1_text, extract_status
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    DATA_TENANT_ID,
                    security_id,
                    cik,
                    form,
                    accession,
                    filing_date,
                    f"https://sec.gov/{accession}",
                    item1_text,
                    extract_status,
                ),
            )


def test_run_gardener_does_not_refire_dismissed_lifecycle_alert_until_new_accession(
    db, monkeypatch
) -> None:
    from domain.scopes import DATA_TENANT_ID
    from domain.thesis import BasketMember, Segment, Thesis
    from repositories import candidate_repo, thesis_repo
    from tests.workspaces import new_workspace

    ws = new_workspace(db, "gardener-lc")
    sid = _seed_workspace_and_security(db, ticker="ZRBX", cik="0009100001", name="ZRBX Systems")
    thesis = Thesis(
        id=uuid4(),
        tenant_id=ws,
        name="Test Card A",
        narrative="Synthetic lifecycle test card",
        segments=[Segment(label="Core")],
        basket=[BasketMember(ticker="ZRBX", role="member", security_id=sid, segment="Core")],
    )
    thesis_repo.upsert(db, thesis)
    [cand] = candidate_repo.upsert_candidates(
        db,
        thesis.id,
        ws,
        [
            candidate_repo.CandidateUpsert(
                security_id=sid,
                ticker="ZRBX",
                company_name="ZRBX Systems",
                state="voting",
                triage_tier=1,
                seen_by_user=True,
            )
        ],
    )
    db.commit()

    subs_v1 = {
        "cik": "0009100001",
        "tickers": [],
        "filings": {
            "recent": {
                "form": ["25-NSE"],
                "accessionNumber": ["0009100001-26-000010"],
                "primaryDocument": ["f25.xml"],
                "filingDate": ["2026-05-01"],
                "items": [""],
                "acceptanceDateTime": ["2026-05-01T15:00:00.000Z"],
            }
        },
    }
    state = {"subs": subs_v1}
    monkeypatch.setattr(gardener_cli, "fetch_submissions", lambda _client, _cik: state["subs"])
    monkeypatch.setattr(
        gardener_cli, "make_form25_checker", lambda _client, _subs, label="": (lambda _a: False)
    )

    def _fact_rows() -> list[tuple]:
        with db.cursor() as cur:
            cur.execute(
                "SELECT tenant_id, event_kind, accession FROM fact_security_lifecycle "
                "WHERE security_id = %s ORDER BY accession",
                (sid,),
            )
            return [(r["tenant_id"], r["event_kind"], r["accession"]) for r in cur.fetchall()]

    # Run 1: populates lifecycle_alert_json and records evidence_json->lifecycle_alert.
    r1 = gardener_cli.run_gardener(
        db, apply=True, allow_live=False, thesis_id=thesis.id, today=date(2026, 5, 10)
    )
    assert r1.errors == []
    assert r1.lifecycle_alerts_written == 1
    assert r1.lifecycle_facts_recorded == 1
    assert _fact_rows() == [(DATA_TENANT_ID, EVENT_DELISTING_FORM25, "0009100001-26-000010")]

    # Same check again, same filing: no second shared row (counted on the table, not the read).
    r1b = gardener_cli.run_gardener(
        db, apply=True, allow_live=False, thesis_id=thesis.id, today=date(2026, 5, 10)
    )
    assert r1b.errors == []
    assert r1b.lifecycle_facts_recorded == 0
    assert r1b.lifecycle_alerts_written == 0
    assert len(_fact_rows()) == 1
    c1 = candidate_repo.get_candidate(db, thesis.id, cand.id, ws)
    assert c1 is not None and c1.lifecycle_alert_json is not None
    assert c1.lifecycle_alert_json["accession"] == "0009100001-26-000010"

    # Operator dismisses the alert (clears lifecycle_alert_json, marks evidence_json dismissed).
    dismissed = candidate_repo.clear_lifecycle_alert(db, thesis.id, cand.id, ws)
    db.commit()
    assert dismissed is not None and dismissed.lifecycle_alert_json is None
    assert dismissed.evidence_json["lifecycle_alert"]["dismissed"] is True

    # Run 2 (next night, same filing still within 180-day window): must NOT re-fire!
    r2 = gardener_cli.run_gardener(
        db, apply=True, allow_live=False, thesis_id=thesis.id, today=date(2026, 5, 11)
    )
    assert r2.errors == []
    assert r2.lifecycle_alerts_written == 0
    c2 = candidate_repo.get_candidate(db, thesis.id, cand.id, ws)
    assert c2 is not None and c2.lifecycle_alert_json is None
    assert c2.evidence_json["lifecycle_alert"]["dismissed"] is True

    # Run 3: a NEW lifecycle filing arrives -> MUST populate lifecycle_alert_json again.
    state["subs"] = {
        "cik": "0009100001",
        "tickers": [],
        "filings": {
            "recent": {
                "form": ["15-12G", "25-NSE"],
                "accessionNumber": ["0009100001-26-000020", "0009100001-26-000010"],
                "primaryDocument": ["f15.htm", "f25.xml"],
                "filingDate": ["2026-05-12", "2026-05-01"],
                "items": ["", ""],
                "acceptanceDateTime": [
                    "2026-05-12T16:00:00.000Z",
                    "2026-05-01T15:00:00.000Z",
                ],
            }
        },
    }
    r3 = gardener_cli.run_gardener(
        db, apply=True, allow_live=False, thesis_id=thesis.id, today=date(2026, 5, 12)
    )
    assert r3.errors == []
    assert r3.lifecycle_alerts_written == 1
    assert r3.lifecycle_facts_recorded == 1
    assert len(_fact_rows()) == 2
    c3 = candidate_repo.get_candidate(db, thesis.id, cand.id, ws)
    assert c3 is not None and c3.lifecycle_alert_json is not None
    assert c3.lifecycle_alert_json["accession"] == "0009100001-26-000020"
    assert c3.lifecycle_alert_json["event_kind"] == EVENT_DEREGISTRATION_FORM15
    assert not c3.evidence_json["lifecycle_alert"].get("dismissed")


def test_run_gardener_preserves_mention_drop_detected_date_until_new_accession(db) -> None:
    from domain.thesis import BasketMember, Segment, Thesis
    from repositories import candidate_repo, term_repo, thesis_repo
    from tests.workspaces import new_workspace

    ws = new_workspace(db, "gardener-md")
    sid = _seed_workspace_and_security(db, ticker="TEST1", cik=None, name="Test Optical Corp")
    thesis = Thesis(
        id=uuid4(),
        tenant_id=ws,
        name="Test Card B",
        narrative="Synthetic mention drop card",
        segments=[Segment(label="Core")],
        basket=[BasketMember(ticker="TEST1", role="member", security_id=sid, segment="Core")],
    )
    thesis_repo.upsert(db, thesis)
    term_repo.replace_terms(
        db,
        thesis.id,
        ws,
        [term_repo.TermInput(term="photonic wafer", tier=TermTier.SIGNAL)],
    )
    [cand] = candidate_repo.upsert_candidates(
        db,
        thesis.id,
        ws,
        [
            candidate_repo.CandidateUpsert(
                security_id=sid,
                ticker="TEST1",
                company_name="Test Optical Corp",
                state="voting",
                triage_tier=1,
                seen_by_user=True,
            )
        ],
    )
    _insert_profile(
        db,
        security_id=sid,
        cik="0009100002",
        form="10-K",
        accession="acc-10k-2024",
        filing_date=date(2025, 2, 15),
        item1_text="Item 1. Business We fabricate photonic wafer substrates.",
    )
    _insert_profile(
        db,
        security_id=sid,
        cik="0009100002",
        form="10-K",
        accession="acc-10k-2025",
        filing_date=date(2026, 2, 15),
        item1_text="Item 1. Business We distribute office supplies.",
    )
    db.commit()

    # Day 1: writes mention_drop with detected_date = 2026-05-10.
    r1 = gardener_cli.run_gardener(
        db, apply=True, allow_live=False, thesis_id=thesis.id, today=date(2026, 5, 10)
    )
    assert r1.errors == []
    assert r1.mention_drops_written == 1
    c1 = candidate_repo.get_candidate(db, thesis.id, cand.id, ws)
    assert c1 is not None
    assert c1.evidence_json["mention_drop"]["detected_date"] == "2026-05-10"
    assert c1.evidence_json["mention_drop"]["current_accession"] == "acc-10k-2025"

    # Day 2 (same two 10-Ks): detected_date MUST stay 2026-05-10.
    r2 = gardener_cli.run_gardener(
        db, apply=True, allow_live=False, thesis_id=thesis.id, today=date(2026, 5, 11)
    )
    assert r2.errors == []
    assert r2.mention_drops_written == 0
    c2 = candidate_repo.get_candidate(db, thesis.id, cand.id, ws)
    assert c2 is not None
    assert c2.evidence_json["mention_drop"]["detected_date"] == "2026-05-10"

    # Newer 10-K accession arrives (prior filing had the term, newest dropped it): updates detected_date.
    with db.cursor() as cur:
        cur.execute(
            "UPDATE security_business_profile SET item1_text = %s WHERE filing_accession = %s",
            ("Item 1. Business We resumed photonic wafer lines.", "acc-10k-2025"),
        )
    _insert_profile(
        db,
        security_id=sid,
        cik="0009100002",
        form="10-K",
        accession="acc-10k-2026",
        filing_date=date(2027, 2, 15),
        item1_text="Item 1. Business We exited hardware entirely.",
    )
    db.commit()

    r3 = gardener_cli.run_gardener(
        db, apply=True, allow_live=False, thesis_id=thesis.id, today=date(2027, 2, 20)
    )
    assert r3.errors == []
    assert r3.mention_drops_written == 1
    c3 = candidate_repo.get_candidate(db, thesis.id, cand.id, ws)
    assert c3 is not None
    assert c3.evidence_json["mention_drop"]["detected_date"] == "2027-02-20"
    assert c3.evidence_json["mention_drop"]["current_accession"] == "acc-10k-2026"


def test_load_two_latest_annual_item1s_skips_errors_and_deduplicates_accessions(db) -> None:
    from domain.scopes import DATA_TENANT_ID

    sid = _seed_workspace_and_security(db, ticker="TEST2", cik="0009100003", name="Test Annual Co")
    _insert_profile(
        db,
        security_id=sid,
        cik="0009100003",
        form="10-K",
        accession="acc-valid-2024",
        filing_date=date(2025, 2, 10),
        item1_text="Prior valid 10-K text.",
    )
    _insert_profile(
        db,
        security_id=sid,
        cik="0009100003",
        form="10-K",
        accession="acc-valid-2025",
        filing_date=date(2026, 2, 10),
        item1_text="Current valid 10-K text.",
    )
    _insert_profile(
        db,
        security_id=sid,
        cik="0009100003",
        form="10-K",
        accession="acc-failed-2026",
        filing_date=date(2027, 2, 10),
        item1_text="Corrupted error fragment.",
        extract_status="error",
    )
    db.commit()

    res = gardener_cli._load_two_latest_annual_item1s(db, sid)
    assert res == ("Prior valid 10-K text.", "Current valid 10-K text.", "acc-valid-2025")

    # Verify duplicate rows of the same filing_accession cannot occupy both slots even without
    # the table's unique index, by shadowing the table with a TEMP table inside this session.
    try:
        with db.cursor() as cur:
            cur.execute("""
                CREATE TEMP TABLE security_business_profile (
                    tenant_id uuid,
                    security_id uuid,
                    form text,
                    filing_accession text,
                    filing_date date,
                    extracted_at timestamptz,
                    item1_text text,
                    extract_status text
                )
                """)
            cur.executemany(
                """
                INSERT INTO security_business_profile VALUES (%s, %s, %s, %s, %s, %s::timestamptz, %s, %s)
                """,
                [
                    (
                        DATA_TENANT_ID,
                        sid,
                        "10-K",
                        "acc-dup-2025",
                        date(2026, 2, 10),
                        "2026-02-10T10:00:00Z",
                        "Older extraction of 2025 10-K",
                        "ok",
                    ),
                    (
                        DATA_TENANT_ID,
                        sid,
                        "10-K",
                        "acc-dup-2025",
                        date(2026, 2, 10),
                        "2026-02-12T10:00:00Z",
                        "Newer extraction of 2025 10-K",
                        "ok",
                    ),
                    (
                        DATA_TENANT_ID,
                        sid,
                        "10-K",
                        "acc-dup-2024",
                        date(2025, 2, 10),
                        "2025-02-10T10:00:00Z",
                        "Distinct 2024 10-K",
                        "ok",
                    ),
                    (
                        DATA_TENANT_ID,
                        sid,
                        "10-K",
                        "acc-err-2026",
                        date(2027, 2, 10),
                        "2027-02-10T10:00:00Z",
                        "Failed extraction text",
                        "error",
                    ),
                ],
            )
        deduped = gardener_cli._load_two_latest_annual_item1s(db, sid)
        assert deduped == (
            "Distinct 2024 10-K",
            "Newer extraction of 2025 10-K",
            "acc-dup-2025",
        )
    finally:
        with db.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS pg_temp.security_business_profile")
        db.commit()


def test_run_gardener_aligns_fund_and_spac_matching_and_uses_launches_only(
    db, pinned_today, monkeypatch
) -> None:
    from domain.scopes import DATA_TENANT_ID
    from domain.thesis import BasketMember, Segment, Thesis
    from radar import fund_repo
    from radar import repo as spac_repo
    from repositories import candidate_repo, thesis_repo
    from tests.workspaces import new_workspace

    ws = new_workspace(db, "gardener-radar")
    sid_co = _seed_workspace_and_security(
        db, ticker="SYN1", cik=None, name="Zirconium Photonics Corp", kind="equity"
    )
    sid_etf_member = _seed_workspace_and_security(
        db, ticker="ETFA", cik=None, name="Alpha Basket ETF", kind="etf"
    )
    sid_new_fund_good = _seed_workspace_and_security(
        db, ticker="SYN2X", cik=None, name="Apex 2x Long Zirconium Photonics ETF", kind="etf"
    )
    sid_new_fund_bad = _seed_workspace_and_security(
        db, ticker="ETFX", cik=None, name="Leveraged ETFA Daily Income ETF", kind="etf"
    )
    # SPAC security with NO security_master.name (NULL) so company_name must come from fact_spac_event.
    sid_spac = _seed_workspace_and_security(
        db, ticker="SPAC1", cik="0009199001", name=None, kind="equity"
    )

    thesis = Thesis(
        id=uuid4(),
        tenant_id=ws,
        name="Test Card C",
        narrative="Synthetic radar alignment card",
        segments=[Segment(label="Core"), Segment(label="ETFs")],
        term_set=[TermSetEntry(term="quantum lattice", tier=TermTier.SIGNAL)],
        basket=[
            BasketMember(ticker="SYN1", role="company", security_id=sid_co, segment="Core"),
            BasketMember(ticker="ETFA", role="etf", security_id=sid_etf_member, segment="ETFs"),
        ],
    )
    thesis_repo.upsert(db, thesis)

    # Seed two Fund Launch Radar filings: one matches SYN1 by company name (not ticker),
    # the other references ETFA (an ETF in the card's ETFs link, which must NOT match as a company).
    fund_repo.record_filing_if_changed(
        db,
        fund_repo.FundFilingRow(
            accession="000910-26-000101",
            form="485APOS",
            filer_ciks=["0009100101"],
            filer_name="Synthetic ETF Trust",
            accepted_at=None,
            filing_date=pinned_today,
            effectiveness_date=None,
            private_to_public=False,
            released_on=None,
            public_date=pinned_today,
            source_ref="https://sec.gov/fund-good",
        ),
    )
    fund_repo.record_series_if_changed(
        db,
        fund_repo.FundSeriesRow(
            accession="000910-26-000101",
            series_key="S009101",
            series_id="S009101",
            series_name="Apex 2x Long Zirconium Photonics ETF",
            kind="new",
            classes=[{"class_id": "C009101", "symbol": "SYN2X"}],
            public_date=pinned_today,
        ),
    )
    fund_repo.record_symbol_if_new(
        db,
        fund_repo.SymbolRow(
            series_id="S009101",
            class_id="C009101",
            symbol="SYN2X",
            source=fund_repo.SOURCE_SEC,
            night=pinned_today,
        ),
    )

    fund_repo.record_filing_if_changed(
        db,
        fund_repo.FundFilingRow(
            accession="000910-26-000102",
            form="485APOS",
            filer_ciks=["0009100102"],
            filer_name="Synthetic ETF Trust",
            accepted_at=None,
            filing_date=pinned_today,
            effectiveness_date=None,
            private_to_public=False,
            released_on=None,
            public_date=pinned_today,
            source_ref="https://sec.gov/fund-bad",
        ),
    )
    fund_repo.record_series_if_changed(
        db,
        fund_repo.FundSeriesRow(
            accession="000910-26-000102",
            series_key="S009102",
            series_id="S009102",
            series_name="Leveraged ETFA Daily Income ETF",
            kind="new",
            classes=[{"class_id": "C009102", "symbol": "ETFX"}],
            public_date=pinned_today,
        ),
    )
    fund_repo.record_symbol_if_new(
        db,
        fund_repo.SymbolRow(
            series_id="S009102",
            class_id="C009102",
            symbol="ETFX",
            source=fund_repo.SOURCE_SEC,
            night=pinned_today,
        ),
    )

    # Seed SPAC event + match with company_name on fact_spac_event.
    spac_repo.record_event_if_changed(
        db,
        spac_repo.SpacEvent(
            cik="0009199001",
            company_name="Synthetic Orbit Acquisition Corp",
            form="8-K",
            filed=pinned_today,
            accession="000919-26-000201",
            source_ref="https://sec.gov/spac-event",
            items=["1.01"],
            security_id=sid_spac,
        ),
        tenant_id=DATA_TENANT_ID,
    )
    spac_repo.record_match_if_changed(
        db,
        spac_repo.SpacMatch(
            thesis_id=thesis.id,
            cik="0009199001",
            accession="000919-26-000201",
            matched_signal=["quantum lattice"],
            matched_broad=[],
            truncated=False,
            source_ref="https://sec.gov/spac-event",
            filed=pinned_today,
        ),
        tenant_id=ws,
    )
    db.commit()

    # Spy on fund_repo.series_views to verify launches_only=True is passed.
    seen_launches_only: list[bool] = []
    orig_series_views = fund_repo.series_views

    def _spy_series_views(conn, *, tenant_id=DATA_TENANT_ID, launches_only=False):
        seen_launches_only.append(launches_only)
        return orig_series_views(conn, tenant_id=tenant_id, launches_only=launches_only)

    monkeypatch.setattr(fund_repo, "series_views", _spy_series_views)

    res = gardener_cli.run_gardener(
        db, apply=True, allow_live=False, thesis_id=thesis.id, today=pinned_today
    )
    assert res.errors == []
    assert seen_launches_only == [True]
    # One fund launch and one SPAC DA, both resolved to a security: each counted once as written.
    assert res.radar_matches_detected == 2
    assert res.radar_matches_written == 2

    cands = {c.security_id: c for c in candidate_repo.list_candidates(db, thesis.id, ws)}
    # Company-name match IS detected; ETF member is NOT falsely matched as a company.
    assert sid_new_fund_good in cands
    assert sid_new_fund_bad not in cands
    # SPAC match without security_master.name receives fact_spac_event.company_name (not raw CIK).
    assert sid_spac in cands
    assert cands[sid_spac].company_name == "Synthetic Orbit Acquisition Corp"


# ---------------------------------------------------------------------------
# What a run did not check
# ---------------------------------------------------------------------------


def _subs(*rows: tuple[str, str, str], tickers=("AAAA",)) -> dict:
    """A filing list of ``(form, filing date, item codes)`` rows."""
    return {
        "cik": "0009990001",
        "tickers": list(tickers),
        "filings": {
            "recent": {
                "form": [r[0] for r in rows],
                "accessionNumber": [f"0009990001-26-{i:06d}" for i in range(len(rows))],
                "primaryDocument": ["d.xml"] * len(rows),
                "filingDate": [r[1] for r in rows],
                "items": [r[2] for r in rows],
                "acceptanceDateTime": [""] * len(rows),
            }
        },
    }


@pytest.mark.parametrize(
    ("row", "want"),
    [
        (("8-K", "2026-03-01", ""), {det_mod.UNREAD_FILING}),  # no item codes
        (("8-K", "", "1.03"), {det_mod.UNREAD_FILING}),  # no date
        (("25-NSE", "", ""), {det_mod.UNREAD_FILING}),
        (("25-NSE", "2026-03-01", ""), {det_mod.UNREAD_FORM25}),  # the checker could not say
        (("8-K", "2025-03-01", ""), set()),  # before the window
        (("8-K", "", "9.01"), set()),  # its items name no lifecycle event
        (("10-K", "", ""), set()),
    ],
)
def test_detect_lifecycle_events_says_which_filings_it_left_unread(row, want) -> None:
    unread: set[str] = set()
    events = detect_lifecycle_events(
        _subs(row), form25_is_other=lambda _a: None, since=date(2026, 1, 1), unread=unread
    )
    assert events == [] and unread == want


def test_an_uncached_form25_of_a_listed_company_is_unread_not_another_class() -> None:
    class _CacheOnly:
        allow_live = False

        def get_text(self, *_a, **_k):
            raise CacheMiss("not cached")

    subs = _subs(("25-NSE", "2026-03-01", ""))
    assert det_mod.make_form25_checker(_CacheOnly(), subs)("0009990001-26-000000") is None


def test_gaps_read_as_plain_sentences_failures_first() -> None:
    g = gaps.GapSkips()
    assert g.finished and g.sentences() == []
    for i in range(12):
        g.add("no_cik", f"T{i:02d}")
    g.add("no_cik", "T00")
    assert g.finished and g.unfinished_parts == ()  # a member the check cannot cover
    g.add("list_not_stored", "AAAA")
    assert not g.finished and g.unfinished_parts == ("lifecycle",) and g.failed_parts == ()
    g.add("profiles_unread")
    assert g.failed_parts == ("entrants",)
    first, *_, last = g.sentences()
    assert first.startswith("The stored business profiles could not be read")
    assert last.startswith("T00, T01,") and "T09 and 2 more: no SEC company number" in last
    with pytest.raises(ValueError):
        g.add("nope")


def test_run_gardener_says_what_it_did_not_check(db, monkeypatch) -> None:
    from domain.thesis import BasketMember, Segment, Thesis
    from repositories import term_repo, thesis_repo
    from tests.workspaces import new_workspace

    ciks = {"MISS": "0009990001", "FAIL": "0009990002", "GOOD": "0009990003", "NCIK": None}
    sids = {t: _seed_workspace_and_security(db, ticker=t, cik=c) for t, c in ciks.items()}
    thesis = Thesis(
        id=uuid4(),
        tenant_id=new_workspace(db, "gardener-gaps"),
        name="Synthetic gaps",
        narrative="Synthetic.",
        segments=[Segment(label="Core")],
        basket=[
            *(
                BasketMember(ticker=t, role="r", security_id=s, segment="Core")
                for t, s in sids.items()
            ),
            BasketMember(ticker="NOID", role="r", segment="Core"),
        ],
    )
    thesis_repo.upsert(db, thesis)
    db.commit()

    def fetch(_client, cik):
        if cik == ciks["MISS"]:
            raise CacheMiss("not cached")
        if cik == ciks["FAIL"]:
            raise RuntimeError("secret detail")
        return _subs(("10-K", "2026-03-01", ""))

    monkeypatch.setattr(gardener_cli, "fetch_submissions", fetch)

    def run():
        return gardener_cli.run_gardener(
            db, apply=True, allow_live=False, thesis_id=thesis.id, today=date(2026, 3, 10)
        )

    assert run().skips.sentences()[-1].startswith("No signal terms on the card")
    term = term_repo.TermInput(term="photonic wafer", tier=TermTier.SIGNAL)
    term_repo.replace_terms(db, thesis.id, thesis.tenant_id, [term])
    db.commit()

    res = run()
    assert not res.skips.finished and res.skips.failed_parts == ("lifecycle",)
    said = res.skips.sentences()
    assert [s.split(":")[0] for s in said] == ["FAIL", "MISS", "NOID", "NCIK"]
    assert "secret detail" not in " ".join(said) and "secret detail" in " ".join(res.errors)
    assert "lifecycle=0 (0 written, 0 facts recorded, not fully checked)" in res.summary
    assert "entrants=0 (0 written)" in res.summary

    # the stored reads fail: the zeros they leave say so
    def broken(*_a, **_k):
        raise RuntimeError("boom")

    monkeypatch.setattr(gardener_cli, "_load_recent_profiles", broken)
    monkeypatch.setattr(gardener_cli, "_load_two_latest_annual_item1s", broken)
    res = run()
    assert res.skips.failed_parts == ("entrants", "lifecycle", "mention_drops")
    assert "entrants=0 (0 written, not fully checked)" in res.summary
    (annual,) = [s for s in res.skips.sentences() if "annual reports" in s]
    assert all(t in annual for t in sids)  # the whole basket: the first failed read ends the check
