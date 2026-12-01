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

from domain.enums import TermTier
from domain.thesis import TermSetEntry
from gardener import detectors as det_mod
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
    import json

    from gardener.detectors import MentionDropSignal

    captured: list[dict] = []

    class _FakeCur:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params):
            captured.append(json.loads(params[0]))

    class _FakeConn:
        def cursor(self):
            return _FakeCur()

    monkeypatch.setattr(gardener_cli, "_load_candidate_repo", lambda: None)
    gardener_cli._write_mention_drop_alert(
        _FakeConn(),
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
