"""Every name Build Studio's discovery leaves out is counted on its run report (#9), never guessed (#11).

Pure unit tests (no DB, no network): fake connections and monkeypatched readers. Companies, tickers and terms
are made up.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from corpus.embedder import VoyageEmbedder
from domain.enums import TermTier
from domain.market_time import market_today
from domain.scopes import DATA_TENANT_ID
from domain.security import Security, SecurityIdentity
from domain.thesis import Segment, TermSetEntry, Thesis
from ingest.edgar import nport
from ingest.edgar.fulltext import _cache_key
from radar.fund_repo import SOURCE_SEC, SeriesView, SymbolRow
from securities.figi import CusipLookupIncomplete
from securities.fund_tickers import FundIdentity
from skips.kinds import FILING_DATE_UNREADABLE
from skips.tally import SkipTally
from workbench import discovery_issues, discovery_v2
from workbench.discovery_v2 import MultiNetRunReport, run_multinet_discovery


class _Efts:
    allow_live = False

    def __init__(self, pages: dict[str, dict[str, Any]]) -> None:
        self.pages = pages

    def get_json(self, url: str, cache_key: str, *, validate: Any = None) -> dict[str, Any]:
        return self.pages.get(cache_key, {"hits": {"total": {"value": 0}, "hits": []}})


class _Conn:
    """A cursor that answers every query with ``rows``, or raises when ``fail`` is set."""

    def __init__(self, rows: list[dict[str, Any]] | None = None, *, fail: bool = False) -> None:
        self.rows = rows or []
        self.fail = fail

    def cursor(self) -> Any:
        conn = self

        class _Cur:
            def __enter__(self) -> Any:
                return self

            def __exit__(self, *args: Any) -> bool:
                return False

            def execute(self, sql: str, params: Any = None) -> None:
                if conn.fail:
                    raise RuntimeError("simulated read fault")

            def fetchall(self) -> list[dict[str, Any]]:
                return list(conn.rows)

        return _Cur()


def _hit(cik: str, name: str, ticker: str) -> dict[str, Any]:
    return {
        "_source": {
            "ciks": [cik],
            "display_names": [f"{name}  ({ticker})  (CIK {cik})"],
            "form": "10-K",
            "file_date": market_today().isoformat(),
            "adsh": f"{cik}-26-000001",
        }
    }


def test_an_efts_filer_with_no_master_row_is_counted_never_bound(monkeypatch):
    bound_cik, unbound_cik = "0000003001", "0000003002"
    sid = uuid4()
    pages = {
        _cache_key("widget lattice", 0): {
            "hits": {
                "total": {"value": 2},
                "hits": [
                    _hit(bound_cik, "Bound Widgets Inc", "BWGT"),
                    _hit(unbound_cik, "Stray Widgets Inc", "SWGT"),
                ],
            }
        }
    }
    sec = Security(
        id=sid, tenant_id=DATA_TENANT_ID, ticker="BWGT", name="Bound Widgets Inc", cik=bound_cik
    )
    monkeypatch.setattr(
        discovery_v2.master,
        "ids_for_ciks",
        lambda conn, ciks, tenant_id=DATA_TENANT_ID: {c: sid for c in ciks if c == bound_cik},
    )
    monkeypatch.setattr(
        discovery_v2.master, "get_many", lambda conn, ids, tenant_id=DATA_TENANT_ID: {sid: sec}
    )
    monkeypatch.setattr(discovery_v2, "identities_for_ciks", lambda edgar, ciks: {})
    monkeypatch.setattr(discovery_v2, "_run_corpus_net", lambda *a, **kw: 0)
    monkeypatch.setattr(discovery_v2, "_run_radar_nets", lambda *a, **kw: (0, 0))
    monkeypatch.setattr(discovery_v2, "_load_corpus_profiles", lambda *a, **kw: {})
    monkeypatch.setattr(discovery_v2, "ground_candidates", lambda *a, **kw: {})

    res = run_multinet_discovery(
        object(),  # type: ignore[arg-type]
        edgar=_Efts(pages),
        research_llm=None,
        decompose_llm=None,
        thesis=Thesis(id=uuid4(), name="Widgets", narrative="n", tenant_id=DATA_TENANT_ID),
        terms=[TermSetEntry(term="widget lattice", tier=TermTier.SIGNAL)],
        include_tail_sweep=False,
    )
    assert [c.ticker for c in res.candidates] == ["BWGT"]  # the stray filer is never guessed (#11)
    assert res.report.efts_unbound_count == 1  # ... and never silent (#9)
    [missing] = res.missing_companies
    assert (missing.cik, missing.name, missing.ticker) == (unbound_cik, "Stray Widgets Inc", "SWGT")
    assert (missing.found_by, missing.form, missing.filed) == (
        "filing search",
        "10-K",
        market_today(),
    )


def _enrich_run(monkeypatch, secs: list[Security], fetched) -> MultiNetRunReport:
    """A run whose filing search finds every company of ``secs``; ``fetched`` stands in for the SEC read."""
    by_id = {s.id: s for s in secs}
    by_cik: dict[str, Any] = {}
    for s in secs:
        by_cik.setdefault(s.cik or f"none-{s.ticker}", s.id)
    pages = {
        _cache_key("widget lattice", 0): {
            "hits": {
                "total": {"value": len(by_cik)},
                "hits": [
                    _hit(c, by_id[i].name or "", by_id[i].ticker or "") for c, i in by_cik.items()
                ],
            }
        }
    }

    def corpus(conn, thesis, terms, *, accums, **kw):
        for s in secs:  # every line of a company, not only the one its CIK binds to
            acc = accums.setdefault(s.id, discovery_v2._CandidateAccum(security_id=s.id))
            acc.discovery_sources.add("corpus_fts")
        return len(secs)

    monkeypatch.setattr(
        discovery_v2.master,
        "ids_for_ciks",
        lambda conn, ciks, tenant_id=DATA_TENANT_ID: {
            c: by_cik[c] for c in ciks if by_id[by_cik[c]].cik
        },
    )
    monkeypatch.setattr(
        discovery_v2.master, "get_many", lambda conn, ids, tenant_id=DATA_TENANT_ID: by_id
    )
    monkeypatch.setattr(discovery_v2, "identities_for_ciks", fetched)
    monkeypatch.setattr(discovery_v2, "_run_corpus_net", corpus)
    monkeypatch.setattr(discovery_v2, "_run_radar_nets", lambda *a, **kw: (0, 0))
    monkeypatch.setattr(discovery_v2, "_load_corpus_profiles", lambda *a, **kw: {})
    monkeypatch.setattr(discovery_v2, "ground_candidates", lambda *a, **kw: {})
    res = run_multinet_discovery(
        object(),  # type: ignore[arg-type]
        edgar=_Efts(pages),
        research_llm=None,
        decompose_llm=None,
        thesis=Thesis(id=uuid4(), name="Widgets", narrative="n", tenant_id=DATA_TENANT_ID),
        terms=[TermSetEntry(term="widget lattice", tier=TermTier.SIGNAL)],
        include_tail_sweep=False,
    )
    assert len(res.candidates) == len(secs)  # every name stays in the run (#9)
    return res.report


def _sec(ticker: str, cik: str | None) -> Security:
    return Security(
        id=uuid4(), tenant_id=DATA_TENANT_ID, ticker=ticker, name=f"{ticker} Widgets", cik=cik
    )


def test_the_report_says_which_names_enrichment_left_out_and_which_it_could_not_read(monkeypatch):
    monkeypatch.setattr(discovery_v2, "_MAX_ENRICH_CIKS", 2)
    secs = [
        _sec("AAAW", "0000005001"),
        _sec("BBBW", "0000005002"),
        _sec("BBBX", "0000005002"),  # the same company's other line
        _sec("CCCW", "0000005003"),
        _sec("DDDW", None),
    ]
    identity = SecurityIdentity(status="active")
    report = _enrich_run(
        monkeypatch,
        secs,
        lambda edgar, ciks: {sid: identity for c, sid in ciks.items() if c != "0000005001"},
    )
    assert (report.enrich_attempted, report.enrich_fetched) == (2, 1)
    assert report.enrich_unread == ["AAAW"]
    assert len(report.enrich_skipped) == report.enrich_skipped_count == 3
    assert set(report.enrich_skipped) == {
        "BBBX: read for BBBW, the same company",
        "CCCW: past the 2-name limit",
        "DDDW: no SEC number",
    }
    assert discovery_issues.build_studio_gaps(report)[:2] == [
        "company details read for 1 of 2 names",
        "company details not looked up for 3 names",
    ]


def test_a_company_with_two_lines_names_the_line_left_without_details(monkeypatch):
    secs = [_sec("BBBW", "0000005002"), _sec("BBBX", "0000005002")]
    identity = SecurityIdentity(status="active")
    report = _enrich_run(
        monkeypatch, secs, lambda edgar, ciks: {sid: identity for sid in ciks.values()}
    )
    assert (report.enrich_attempted, report.enrich_fetched) == (1, 1)
    assert report.enrich_skipped == ["BBBW: read for BBBX, the same company"]


def test_business_text_hits_with_no_id_and_a_failed_query_are_on_the_report(monkeypatch):
    sid = uuid4()

    def fake_hybrid(conn, query_text, tenant_id=None):
        if "Link B" in query_text:
            raise RuntimeError("search down")
        return [{"security_id": sid, "source": "corpus_fts"}, {"security_id": None}]

    monkeypatch.setattr(
        discovery_v2.importlib,
        "import_module",
        lambda name: SimpleNamespace(hybrid_search=fake_hybrid),
    )
    thesis = Thesis(
        id=uuid4(),
        name="Widgets",
        narrative="n",
        tenant_id=DATA_TENANT_ID,
        segments=[Segment(label="Link A"), Segment(label="Link B")],
    )
    report = MultiNetRunReport()
    accums: dict[Any, Any] = {}
    hits = discovery_v2._run_corpus_net(
        object(),  # type: ignore[arg-type]
        thesis,
        [],
        scope_segment=None,
        data_tenant_id=DATA_TENANT_ID,
        accums=accums,
        report=report,
    )
    assert hits == 1 and set(accums) == {sid}
    assert report.corpus_no_id_count == 1
    assert report.failed_nets == [f"business-text search (1 of {len(thesis.segments)} queries)"]


def test_a_query_with_no_vector_is_named_as_a_search_by_words_only(monkeypatch):
    """The embedding provider failed for one of two queries: the hits stay, and the report says which half of
    the search did not run."""
    sid = uuid4()

    def fake_hybrid(conn, query_text, tenant_id=None):
        if "Link B" in query_text:
            assert VoyageEmbedder(api_key="").embed_query(query_text) == b""
        return [{"security_id": sid, "source": "corpus_fts"}]

    monkeypatch.setattr(
        discovery_v2.importlib,
        "import_module",
        lambda name: SimpleNamespace(hybrid_search=fake_hybrid),
    )
    thesis = Thesis(
        id=uuid4(),
        name="Widgets",
        narrative="n",
        tenant_id=DATA_TENANT_ID,
        segments=[Segment(label="Link A"), Segment(label="Link B")],
    )
    queries = len(thesis.segments)
    report = MultiNetRunReport()
    hits = discovery_v2._run_corpus_net(
        object(),  # type: ignore[arg-type]
        thesis,
        [],
        scope_segment=None,
        data_tenant_id=DATA_TENANT_ID,
        accums={},
        report=report,
    )
    assert hits == queries
    assert report.failed_nets == [f"business-text search by meaning (1 of {queries} queries)"]


def _radar_fakes(monkeypatch, *, fund_fails: bool = False) -> uuid4:
    bound = uuid4()
    views = [
        SeriesView(
            accession="0009999999-26-000001",
            form="485APOS",
            filer_name="Example Trust",
            filer_ciks=["0009999999"],
            public_date=date(2026, 10, 1),
            private_to_public=False,
            effectiveness_date=None,
            series_key="S000099991",
            series_id="S000099991",
            series_name="Example Widget Lattice ETF",
            kind="new",
        )
    ]
    symbols = [
        SymbolRow("S000099991", "C000099991", "wglx", SOURCE_SEC, date(2026, 10, 2)),
        SymbolRow("S000099991", "C000099992", "wgly", SOURCE_SEC, date(2026, 10, 2)),
    ]

    def series_views(c, *, tenant_id, launches_only=True):
        if fund_fails:
            raise RuntimeError("fund table down")
        return views

    monkeypatch.setattr(discovery_v2.fund_repo, "series_views", series_views)
    monkeypatch.setattr(discovery_v2.fund_repo, "symbol_rows", lambda c, *, tenant_id: symbols)
    monkeypatch.setattr(
        discovery_v2.master,
        "ids_for_tickers",
        lambda c, tkrs, *, tenant_id: {t: bound for t in tkrs if t == "WGLX"},
    )
    monkeypatch.setattr(
        discovery_v2.master,
        "ids_for_ciks",
        lambda c, ciks, *, tenant_id: {k: bound for k in ciks if k == "0000004001"},
    )
    return bound


def test_radar_matches_with_no_master_row_are_counted(monkeypatch):
    _radar_fakes(monkeypatch)
    rows = [
        {"cik": "0000004001", "accession": "a1", "matched_signal": ["widget lattice"]},
        {"cik": "0000004002", "accession": "a2", "matched_signal": ["widget lattice"]},
        {"cik": None, "accession": "a3", "matched_signal": []},
    ]
    report = MultiNetRunReport()
    tally = SkipTally()
    spac_hits, fund_hits = discovery_v2._run_radar_nets(
        _Conn(rows),  # type: ignore[arg-type]
        Thesis(id=uuid4(), name="Widgets", narrative="n", tenant_id=DATA_TENANT_ID),
        [discovery_v2._NormalizedTerm(term="widget lattice", tier=TermTier.SIGNAL)],
        data_tenant_id=DATA_TENANT_ID,
        workspace_tenant_id=DATA_TENANT_ID,
        accums={},
        report=report,
        tally=tally,
    )
    assert (spac_hits, fund_hits) == (1, 1)
    assert [(m.found_by, m.company) for m in tally] == [
        ("SPAC radar", "cik:0000004002"),
        ("SPAC radar", "filing:a3"),
        ("fund radar", "ticker:WGLY"),
    ]
    assert report.spac_unbound_count == 2
    assert report.fund_unbound_count == 1  # WGLY: the launch's other class, not in the master
    assert report.failed_nets == []


def test_a_matched_launch_with_no_symbol_is_counted_once_per_fund(monkeypatch):
    _radar_fakes(monkeypatch)
    monkeypatch.setattr(discovery_v2.fund_repo, "symbol_rows", lambda c, *, tenant_id: [])
    [launch] = discovery_v2.fund_repo.series_views(None, tenant_id=DATA_TENANT_ID)
    views = [
        launch,
        replace(launch, accession="0009999999-26-000002"),  # the same fund's second filing
        replace(
            launch, series_key="k2", series_id=None
        ),  # a second fund, with no series number yet
        replace(launch, series_key="k3", series_name="Example Bond ETF"),  # matches no term
        replace(launch, series_key="k4", private_to_public=True),  # not a launch
    ]
    monkeypatch.setattr(discovery_v2.fund_repo, "series_views", lambda c, **kw: views)
    report = MultiNetRunReport()
    hits = discovery_v2._run_radar_nets(
        _Conn(),  # type: ignore[arg-type]
        Thesis(id=uuid4(), name="Widgets", narrative="n", tenant_id=DATA_TENANT_ID),
        [discovery_v2._NormalizedTerm(term="widget lattice", tier=TermTier.SIGNAL)],
        data_tenant_id=DATA_TENANT_ID,
        workspace_tenant_id=DATA_TENANT_ID,
        accums={},
        report=report,
    )
    assert hits == (0, 0)
    assert (report.fund_no_symbol_count, report.fund_unbound_count) == (2, 0)


def test_names_past_the_grounding_limit_are_counted_and_keep_their_tier(monkeypatch):
    secs = [_sec(f"{c}{c}{c}W", f"000000600{i}") for i, c in enumerate("ABC")]
    whole = _enrich_run(monkeypatch, secs, lambda edgar, ciks: {})
    monkeypatch.setattr(discovery_v2, "_MAX_GROUND_CANDIDATES", 2)
    cut = _enrich_run(monkeypatch, secs, lambda edgar, ciks: {})
    assert (whole.grounding_attempted, whole.grounding_skipped_count) == (3, 0)
    assert (cut.grounding_attempted, cut.grounding_skipped_count) == (2, 1)
    tiers = ("tier1_count", "tier2_count", "tier3_count")
    assert [getattr(cut, t) for t in tiers] == [getattr(whole, t) for t in tiers]


def test_a_failed_radar_read_is_named_not_only_logged(monkeypatch):
    _radar_fakes(monkeypatch, fund_fails=True)
    report = MultiNetRunReport()
    assert discovery_v2._run_radar_nets(
        _Conn(fail=True),  # type: ignore[arg-type]
        Thesis(id=uuid4(), name="Widgets", narrative="n", tenant_id=DATA_TENANT_ID),
        [discovery_v2._NormalizedTerm(term="widget lattice", tier=TermTier.SIGNAL)],
        data_tenant_id=DATA_TENANT_ID,
        workspace_tenant_id=DATA_TENANT_ID,
        accums={},
        report=report,
    ) == (0, 0)
    assert report.failed_nets == ["SPAC radar", "fund radar"]


def _holding(name: str | None, *, ticker: str | None, cusip: str | None, pct: float) -> Any:
    return nport.Holding(
        name=name, cusip=cusip, isin=None, ticker=ticker, val_usd=None, pct_val=pct
    )


def test_the_etf_net_reports_unread_funds_and_keeps_every_funds_weight(monkeypatch):
    """Each attached ETF the net cannot read is named with its reason; a nameless holding is counted; an
    unresolved holding held by two funds keeps both weights; two holdings that share a name but carry different
    tickers stay two rows (the Inbox keys an unbound row on ticker and name)."""
    ids = {
        k: uuid4()
        for k in (
            "good1",
            "good2",
            "noseries",
            "nofiling",
            "absent",
            "broken",
            "undated",
            "linkless",
        )
    }
    secs = {
        sid: Security(id=sid, tenant_id=DATA_TENANT_ID, ticker=k.upper()[:5], name=f"{k} fund")
        for k, sid in ids.items()
        if k != "absent"
    }
    holdings = {
        "S1": [
            _holding("Zeta Gadgets Ltd", ticker=None, cusip="Z00000001", pct=2.0),
            _holding("   ", ticker=None, cusip=None, pct=0.5),
            _holding("Omega Parts", ticker="OMGX", cusip=None, pct=1.0),
        ],
        "S2": [
            _holding("ZETA GADGETS LTD", ticker=None, cusip="Z00000001", pct=3.0),
            _holding("Omega Parts", ticker="OMGY", cusip=None, pct=1.5),
        ],
    }
    series = {
        "GOOD1": "S1",
        "GOOD2": "S2",
        "NOFIL": "S3",
        "BROKE": "S4",
        "UNDAT": "S5",
        "LINKL": "S6",
    }

    def resolve(ticker, *, allow_live=False):
        sid = series.get(ticker)
        return FundIdentity(trust_cik="0000005000", series_id=sid, class_id="C1") if sid else None

    def listed(edgar, series_id, *, asof, skips, dropped):
        if series_id == "S3":
            return []
        if series_id == "S6":
            dropped.append(nport.NO_ACCESSION)
            return []
        if series_id == "S1":
            dropped += [nport.NO_ACCESSION, "acc-linkless"]
        if series_id == "S5":
            skips.skip(FILING_DATE_UNREADABLE, "acc-undated", "the date is blank")
            return []
        if series_id == "S2":
            skips.skip(FILING_DATE_UNREADABLE, "acc-newer", "the date is blank")
            dropped.append(nport.NO_ACCESSION)
        if series_id == "S4":
            raise RuntimeError("feed down")
        ref = nport.NportFilingRef(
            accession=f"acc-{series_id}",
            filed=date(2026, 9, 1),
            trust_cik="0000005000",
            is_amendment=False,
            index_url=f"https://www.sec.gov/{series_id}",
        )
        return [ref]

    monkeypatch.setattr(
        discovery_v2.master,
        "get_many",
        lambda conn, wanted, tenant_id=DATA_TENANT_ID: {i: secs[i] for i in wanted if i in secs},
    )
    monkeypatch.setattr(discovery_v2.master, "ids_for_tickers", lambda *a, **kw: {})
    monkeypatch.setattr(discovery_v2.fund_tickers, "resolve", resolve)
    monkeypatch.setattr(discovery_v2.nport, "listed_nports", listed)
    monkeypatch.setattr(discovery_v2.nport, "fetch_nport", lambda edgar, cik, acc: acc)
    monkeypatch.setattr(
        discovery_v2.nport,
        "parse_nport_holdings",
        lambda xml: nport.NportReport(
            series_id=xml.removeprefix("acc-"),
            report_date=date(2026, 8, 31),
            series_name=None,
            holdings=holdings[xml.removeprefix("acc-")],
        ),
    )

    def map_cusip(cusips, allow_live=False):
        raise CusipLookupIncomplete({}, frozenset(cusips))

    monkeypatch.setattr(discovery_v2.figi, "map_cusip", map_cusip)

    report = MultiNetRunReport()
    hits, unresolved = discovery_v2._run_etf_net(
        object(),  # type: ignore[arg-type]
        _Efts({}),
        list(ids.values()),
        data_tenant_id=DATA_TENANT_ID,
        accums={},
        report=report,
    )
    assert hits == 0
    rows = {(u.ticker, u.name): u for u in unresolved}
    assert set(rows) == {
        (None, "Zeta Gadgets Ltd"),
        ("OMGX", "Omega Parts"),
        ("OMGY", "Omega Parts"),
    }
    weights = rows[(None, "Zeta Gadgets Ltd")].evidence_json["etf_weights"]
    assert [(w["etf_ticker"], w["pct_val"]) for w in weights] == [("GOOD1", 2.0), ("GOOD2", 3.0)]
    assert report.etf_nameless_count == 1
    # a failed ticker lookup is on the report, and its holdings stay as unresolved rows (above)
    assert report.etf_lookup_failed == [
        "GOOD1: the ticker lookup failed for 1 holding",
        "GOOD2: the ticker lookup failed for 1 holding",
    ]
    assert report.etf_unread == [
        "GOOD1: 2 listed N-PORT filings had no accession number or trust link, so the holdings filed "
        "2026-09-01 were used and may be older",
        "GOOD2: the filing date of N-PORT acc-newer could not be read and 1 listed N-PORT filing had no "
        "accession number or trust link, so the holdings filed 2026-09-01 were used and may be older",
        "NOSER: no fund series found for the ticker",
        "NOFIL: no N-PORT holdings filing found",
        "an attached ETF: not in the company master",
        "BROKE: the holdings could not be read",
        "UNDAT: no N-PORT holdings filing with a readable date",
        "LINKL: no N-PORT holdings filing found (1 listed N-PORT filing had no accession number or trust "
        "link)",
    ]


def test_a_lookup_that_fails_partway_binds_the_holdings_it_answered(monkeypatch):
    """The answered holding is a matched company in the same run; the unanswered ones stay unresolved, and
    the report counts the holdings (one CUSIP held on two lines is two)."""
    etf, sid = uuid4(), uuid4()

    def holding(name: str, cusip: str) -> nport.Holding:
        return nport.Holding(
            name=name, cusip=cusip, isin=None, ticker=None, val_usd=None, pct_val=1.0
        )

    holdings = [
        holding("Answered Widgets", "AAA111111"),
        holding("Unanswered Widgets", "bbb222222"),
        holding("Unanswered Widgets", "bbb222222"),
    ]
    sec = Security(id=etf, tenant_id=DATA_TENANT_ID, ticker="ZZQE", name="Widget Fund")
    monkeypatch.setattr(discovery_v2.master, "get_many", lambda *a, **kw: {etf: sec})
    monkeypatch.setattr(
        discovery_v2.master,
        "ids_for_tickers",
        lambda conn, tickers, tenant_id=DATA_TENANT_ID: {t: sid for t in tickers if t == "AWGT"},
    )
    monkeypatch.setattr(
        discovery_v2.fund_tickers,
        "resolve",
        lambda ticker, *, allow_live=False: FundIdentity(
            trust_cik="0000005000", series_id="S1", class_id="C1"
        ),
    )
    monkeypatch.setattr(
        discovery_v2.nport,
        "listed_nports",
        lambda edgar, series_id, *, asof, skips, dropped: [
            nport.NportFilingRef(
                accession="acc-S1",
                filed=date(2026, 9, 1),
                trust_cik="0000005000",
                is_amendment=False,
                index_url="https://www.sec.gov/S1",
            )
        ],
    )
    monkeypatch.setattr(discovery_v2.nport, "fetch_nport", lambda edgar, cik, acc: acc)
    monkeypatch.setattr(
        discovery_v2.nport,
        "parse_nport_holdings",
        lambda xml: nport.NportReport(
            series_id="S1", report_date=date(2026, 8, 31), series_name=None, holdings=holdings
        ),
    )

    def map_cusip(cusips, allow_live=False):
        raise CusipLookupIncomplete({"AAA111111": "AWGT"}, frozenset({"BBB222222"}))

    monkeypatch.setattr(discovery_v2.figi, "map_cusip", map_cusip)
    report = MultiNetRunReport()
    accums: dict[Any, Any] = {}
    hits, unresolved = discovery_v2._run_etf_net(
        _Conn(),  # type: ignore[arg-type]
        _Efts({}),
        [etf],
        data_tenant_id=DATA_TENANT_ID,
        accums=accums,
        report=report,
    )
    assert hits == 1 and set(accums) == {sid}
    assert [u.name for u in unresolved] == ["Unanswered Widgets"]
    assert report.etf_lookup_failed == ["ZZQE: the ticker lookup failed for 2 holdings"]


def test_a_fund_filing_passed_over_is_named_and_the_next_one_is_used(monkeypatch):
    """The fund's newest filing could not be read, so its older holdings are used with a warning; a fund with
    no usable filing says why."""
    etfs = {uuid4(): "ZZQA", uuid4(): "ZZQB"}
    secs = {
        i: Security(id=i, tenant_id=DATA_TENANT_ID, ticker=t, name=f"{t} fund")
        for i, t in etfs.items()
    }

    def listed(edgar, series_id, *, asof, skips, dropped):
        return [
            nport.NportFilingRef(
                accession=f"{series_id}-{n}",
                filed=filed,
                trust_cik="0000005000",
                is_amendment=False,
                index_url=f"https://www.sec.gov/{series_id}-{n}",
            )
            for n, filed in ((2, date(2026, 8, 28)), (1, date(2026, 5, 28)))
        ]

    def parse(accession):
        if accession != "ZZQA-1":
            raise ValueError("cut off")
        return nport.NportReport(
            series_id="ZZQA",
            report_date=date(2026, 3, 31),
            series_name=None,
            holdings=[_holding("Zeta Gadgets", ticker="ZZGX", cusip=None, pct=1.0)],
        )

    monkeypatch.setattr(discovery_v2.master, "get_many", lambda *a, **kw: secs)
    monkeypatch.setattr(discovery_v2.master, "ids_for_tickers", lambda *a, **kw: {})
    monkeypatch.setattr(
        discovery_v2.fund_tickers,
        "resolve",
        lambda ticker, *, allow_live=False: FundIdentity(
            trust_cik="0000005000", series_id=ticker, class_id="C1"
        ),
    )
    monkeypatch.setattr(discovery_v2.nport, "listed_nports", listed)
    monkeypatch.setattr(discovery_v2.nport, "fetch_nport", lambda edgar, cik, acc: acc)
    monkeypatch.setattr(discovery_v2.nport, "parse_nport_holdings", parse)
    report = MultiNetRunReport()
    _, unresolved = discovery_v2._run_etf_net(
        _Conn(),  # type: ignore[arg-type]
        _Efts({}),
        list(etfs),
        data_tenant_id=DATA_TENANT_ID,
        accums={},
        report=report,
    )
    assert [u.name for u in unresolved] == ["Zeta Gadgets"]
    assert report.etf_unread == [
        "ZZQA: N-PORT ZZQA-2 could not be read, so the holdings filed 2026-05-28 were used and may be older",
        "ZZQB: no N-PORT holdings filing could be used (N-PORT ZZQB-2 could not be read, N-PORT ZZQB-1 "
        "could not be read)",
    ]


def test_the_new_counts_reach_the_issue_log_as_counts_only():
    report = MultiNetRunReport(
        efts_unbound_count=40,
        failed_nets=["SPAC radar"],
        etf_unread=[
            "SECRT: no N-PORT holdings filing found",
            "SECRU: the filing date of N-PORT acc-newer could not be read, so an older one was used",
        ],
        corpus_no_id_count=2,
        etf_nameless_count=1,
        tail_unbulleted_count=1,
        tail_unbulleted_lines=["Secret Gadgets (SECRV) — a widget maker"],
        grounding_skipped_count=12,
        business_text_unread=3,
        run_not_saved=True,
    )
    gaps = discovery_issues.build_studio_gaps(report)
    assert gaps == [
        "failed: SPAC radar",
        "2 attached ETFs not read, or read from what may be an older filing",
        "2 business-text hits with no id",
        "1 fund holding with no name",
        "12 names past the grounding limit",
        "business text not read for 3 names",
        "the run was not saved",
    ]
    assert not any(
        "SECR" in g or "acc-newer" in g for g in gaps
    )  # a ticker never reaches the steward's log
    # a name dropped for having no master row is expected on most runs: on the report only, never a gap
    expected = MultiNetRunReport(efts_unbound_count=40, fund_no_symbol_count=2)
    assert discovery_issues.build_studio_gaps(expected) == []


def test_sweep_lines_with_no_bullet_ride_an_issue_and_never_make_one(monkeypatch):
    sent: list[str] = []
    monkeypatch.setattr(
        discovery_issues.ops_issue, "report", lambda kind, **kw: sent.append(kw["message"])
    )
    quiet = MultiNetRunReport(tail_unbulleted_count=2, tail_unbulleted_lines=["Secret (SECRV)"])
    discovery_issues.report_degraded(discovery_issues.BUILD_STUDIO, None, quiet)
    assert sent == []
    quiet.failed_nets = ["SPAC radar"]
    discovery_issues.report_degraded(discovery_issues.BUILD_STUDIO, None, quiet)
    assert sent == [
        "failed: SPAC radar · 2 sweep lines outside the list format, each kept as a row"
    ]
