"""Pure unit tests for the SEC Business-Description Corpus Engine (`backend/corpus/`).

Zero database connections and zero network requests: verifies section extraction (10-K Item 1,
20-F Item 4, 40-F Business Overview, S-1/F-1 Business & Prospectus Summary, segment passages),
TOC & cross-reference skipping, chunking, float16 pack/unpack/cosine math, pluggable embedder
selection & fail-open behavior, RRF hybrid search & watermark cache invalidation, and CLI flags.
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from corpus import embedder as emb_mod
from corpus import search as search_mod
from corpus.embedder import (
    NoOpEmbedder,
    OpenAIEmbedder,
    VoyageEmbedder,
    batch_cosine_similarities,
    cosine_similarity,
    get_embedder,
    pack_f16,
    unpack_f16,
    watch_failures,
)
from corpus.extract_sections import (
    MAX_SECTION_CHARS,
    _pick_best_filing,
    chunk_section,
    extract_item1_10k,
    extract_item4_annual,
    extract_profile_for_cik,
    extract_s1_business,
    extract_segment_text,
)
from corpus.search import (
    RRF_K,
    CorpusWatermark,
    _ChunkHit,
    clear_embedding_cache,
    fuse_rrf,
    hybrid_search,
)
from ingest import CacheMiss
from ingest.edgar.client import EdgarClient
from pipeline import business_corpus as corpus_cli
from skips.kinds import FILING_DATE_UNREADABLE
from skips.tally import Skip, SkipTally

# ---------------------------------------------------------------------------
# Section extraction tests
# ---------------------------------------------------------------------------


def test_extract_item1_10k_skips_toc_and_stops_before_item1a() -> None:
    toc = (
        "TABLE OF CONTENTS PART I Item 1. Business 4 Item 1A. Risk Factors 19 "
        "Item 1B. Unresolved Staff Comments 34 Item 2. Properties 35 "
    )
    body = (
        "PART I ITEM 1. BUSINESS Overview Acme Photonics designs and manufactures "
        "high-power silicon photonics transceivers and optical interconnects for hyperscale "
        "AI data centers. Our manufacturing facilities in Oregon produce indium phosphide "
        "lasers and co-packaged optics modules. For a discussion of supply-chain risks, "
        "see Item 1A. Risk Factors below. We also supply optical switching gear to cloud "
        "operators worldwide with long-term capacity agreements and multi-year product roadmaps. "
        "ITEM 1A. RISK FACTORS Investing in our common stock involves a high degree of risk, "
        "including customer concentration and semiconductor cycle downturns."
    )
    extracted = extract_item1_10k(toc + body)
    assert extracted is not None
    assert "silicon photonics transceivers" in extracted
    assert "optical switching gear" in extracted
    # Inline cross-reference did not cut off the section prematurely, while real Item 1A did.
    assert "see Item 1A. Risk Factors below." in extracted
    assert "Investing in our common stock involves a high degree of risk" not in extracted


def test_extract_item1_10k_caps_at_max_chars() -> None:
    sentence = "We manufacture grid-scale high-voltage transformers for electrical substations. "
    body = "ITEM 1. BUSINESS " + (sentence * 700) + " ITEM 1A. RISK FACTORS Risks apply."
    extracted = extract_item1_10k(body)
    assert extracted is not None
    assert len(extracted) <= MAX_SECTION_CHARS
    assert "Risks apply" not in extracted


def test_extract_item4_annual_20f_and_40f() -> None:
    doc_20f = (
        "Table of Contents Item 4. Information on the Company 12 Item 4A. Unresolved Staff Comments 40 "
        "Item 4. Information on the Company History and Development of the Company Nordic Grids ASA "
        "develops high-voltage direct current subsea transmission cables and offshore converter "
        "stations across Northern Europe. Our factories operate under long-term utility framework "
        "agreements supplying interconnectors and offshore wind transmission corridors globally. "
        "Item 4A. Unresolved Staff Comments None."
    )
    res_20f = extract_item4_annual(doc_20f)
    assert res_20f is not None
    assert "subsea transmission cables" in res_20f
    assert "Unresolved Staff Comments None" not in res_20f

    doc_40f = (
        "ANNUAL INFORMATION FORM DESCRIPTION OF THE BUSINESS Boreal Uranium Corp. is a Canadian "
        "mineral exploration and development company focused on high-grade uranium deposits in the "
        "Athabasca Basin of Saskatchewan. We hold a 100% interest in three advanced-stage ISR "
        "and underground mining projects backed by long-term nuclear utility offtake contracts. "
        "RISK FACTORS Commodity price volatility may adversely affect operations."
    )
    res_40f = extract_item4_annual(doc_40f)
    assert res_40f is not None
    assert "Athabasca Basin" in res_40f
    assert "Commodity price volatility" not in res_40f


def test_extract_s1_business_prefers_business_and_falls_back_to_summary() -> None:
    doc_s1 = (
        "PROSPECTUS SUMMARY Brief summary only. "
        "OUR BUSINESS Overview Nova Psychedelics Inc. is a clinical-stage biopharmaceutical company "
        "developing proprietary psilocybin and synthetic tryptamine therapies for treatment-resistant "
        "depression and post-traumatic stress disorder. Our lead candidate NP-101 completed Phase 2b "
        "clinical trials across 24 North American specialty clinics with Breakthrough Therapy status. "
        "RISK FACTORS Clinical development is uncertain and expensive."
    )
    res = extract_s1_business(doc_s1)
    assert res is not None
    assert "psilocybin and synthetic tryptamine" in res
    assert "Clinical development is uncertain" not in res

    summary_only = (
        "PROSPECTUS SUMMARY We are a newly formed specialty materials company producing ultra-pure "
        "synthetic graphite anode materials for domestic lithium-ion battery gigafactories. Our "
        "continuous graphitization furnaces lower energy consumption and eliminate foreign precursor "
        "bottlenecks for North American electric vehicle and grid storage manufacturers. "
        "USE OF PROCEEDS We estimate net proceeds will be used for capital expenditures."
    )
    res_summary = extract_s1_business(summary_only)
    assert res_summary is not None
    assert "synthetic graphite anode" in res_summary
    assert "estimate net proceeds" not in res_summary


def test_extract_segment_text_uses_segment_passages() -> None:
    filing = (
        "Note 14. Segment Information The Company operates in two reportable segments: "
        "Grid Transformers and Industrial Controls. For fiscal year 2025, Grid Transformers "
        "generated revenue of $1,420,000 thousand and Industrial Controls generated revenue of "
        "$380,000 thousand, for total consolidated revenue of $1,800,000 thousand."
    )
    seg = extract_segment_text(filing, "https://sec.gov/example")
    assert seg is not None
    assert "$1,420,000" in seg
    assert "Grid Transformers" in seg
    assert extract_segment_text("No financial disclosures here.", "https://sec.gov/empty") is None


def test_chunk_section_overlapping_and_capped() -> None:
    para = "Small modular nuclear reactors provide dispatchable carbon-free baseload electricity. "
    long_text = para * 200  # ~17,000 chars
    chunks = chunk_section(
        long_text, section="item1", max_chars=3200, overlap_chars=400, max_chunks=6
    )
    assert 2 <= len(chunks) <= 6
    assert [idx for idx, _ in chunks] == list(range(len(chunks)))
    for _, txt in chunks:
        assert 0 < len(txt) <= 3200


def test_extract_profile_for_cik_cached_10k_and_honest_missing(tmp_path: Path) -> None:
    cik = "0001234567"
    acc_10k = "0001234567-26-000010"
    acc_s1 = "0001234567-25-000002"
    subs_dir = tmp_path / "submissions"
    subs_dir.mkdir(parents=True)
    (subs_dir / f"CIK{cik}.json").write_text(
        json.dumps(
            {
                "cik": cik,
                "filings": {
                    "recent": {
                        "form": ["10-K", "S-1"],
                        "accessionNumber": [acc_10k, acc_s1],
                        "primaryDocument": ["acme-20251231.htm", "s1.htm"],
                        "filingDate": ["2026-02-20", "2025-06-10"],
                        "reportDate": ["2025-12-31", ""],
                        "acceptanceDateTime": [
                            "2026-02-20T16:30:00.000Z",
                            "2025-06-10T15:00:00.000Z",
                        ],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    form_dir = tmp_path / "forms" / acc_10k
    form_dir.mkdir(parents=True)
    (form_dir / "acme-20251231.htm").write_text(
        "<html><body><h1>Item 1. Business</h1><p>"
        "Acme Grid Solutions manufactures solid-state circuit breakers and HVDC substation "
        "switchgear for transmission utilities across North America and Europe. Our proprietary "
        "silicon carbide power modules cut switching losses and protect AI data-center power feeds "
        "from fault currents under long-term utility supply agreements."
        "</p><h1>Item 1A. Risk Factors</h1><p>Supply risks exist.</p>"
        "<p>Note 8 Reportable Segment: HVDC Switchgear revenue was $520,000 thousand.</p></body></html>",
        encoding="utf-8",
    )

    client = EdgarClient(cache_dir=tmp_path, allow_live=False)
    profile = extract_profile_for_cik(client, cik)
    assert profile.extract_status == "ok"
    assert profile.form == "10-K"
    assert profile.filing_accession == acc_10k
    assert profile.filing_date == date(2026, 2, 20)
    assert profile.item1_text is not None and "solid-state circuit breakers" in profile.item1_text
    assert profile.segment_text is not None and "$520,000" in profile.segment_text
    assert any(sec == "item1" for sec, _, _ in profile.chunks)
    assert any(sec == "segment" for sec, _, _ in profile.chunks)

    # Company with zero qualifying filings returns extract_status='no_filing' honestly.
    cik_empty = "0009999999"
    (subs_dir / f"CIK{cik_empty}.json").write_text(
        json.dumps(
            {
                "cik": cik_empty,
                "filings": {
                    "recent": {
                        "form": ["8-K"],
                        "accessionNumber": ["x"],
                        "primaryDocument": ["x.htm"],
                        "filingDate": ["2026-01-01"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    empty_profile = extract_profile_for_cik(client, cik_empty)
    assert empty_profile.extract_status == "no_filing"
    assert empty_profile.chunks == ()


def _listing(*rows: tuple[str, str, str]) -> dict[str, Any]:
    """A filing list, newest first, of (form, filing date, main document)."""
    return {
        "filings": {
            "recent": {
                "form": [r[0] for r in rows],
                "accessionNumber": [f"A-{i}" for i in range(len(rows))],
                "primaryDocument": [r[2] for r in rows],
                "filingDate": [r[1] for r in rows],
            }
        }
    }


@pytest.mark.parametrize(
    "rows, picked, undated",
    [
        ([("10-K", "2026-02-20", "a"), ("S-1", "2025-06-10", "b")], "A-0", []),
        ([("10-K", "", "a"), ("10-K", "2025-02-20", "b")], "A-1", ["A-0"]),
        ([("10-K", "soon", "a"), ("S-1", "2025-06-10", "b")], "A-1", ["A-0"]),
        ([("S-1", "", "a"), ("S-1", "2025-06-10", "b")], "A-1", ["A-0"]),
        ([("10-K", "2026-02-20", "a"), ("10-K", "", "b")], "A-0", []),
        ([("10-K", "", ""), ("10-K", "2025-02-20", "b")], "A-1", []),
        ([("10-K", "", "a")], None, ["A-0"]),
    ],
)
def test_a_filing_with_no_readable_date_is_counted_and_never_changes_the_pick(
    rows, picked, undated
) -> None:
    tally: SkipTally[Skip] = SkipTally()
    skips = tally.reporter(security_id=None, ticker=None, cik="0000000001")
    got = _pick_best_filing(_listing(*rows), skips)
    assert got == _pick_best_filing(_listing(*rows))
    assert (got[1]["accession"] if got else None) == picked
    assert [(s.kind, s.accession) for s in tally] == [(FILING_DATE_UNREADABLE, a) for a in undated]


def test_the_corpus_run_names_an_undated_filing_and_still_exits_clean(monkeypatch, capsys) -> None:
    result = corpus_cli.CorpusRunResult(mode="backfill", applied=False)
    result.undated.reporter(security_id=None, ticker=None, cik="0000000001").skip(
        FILING_DATE_UNREADABLE, "A-0", "no date", form="10-K"
    )
    monkeypatch.setattr(corpus_cli, "connect", lambda: type("C", (), {"close": lambda s: None})())
    monkeypatch.setattr(corpus_cli, "run_corpus_ingest", lambda *a, **k: result)
    assert corpus_cli.main([]) == 0
    out = capsys.readouterr().out
    assert "1 filing(s) left out for an unreadable date" in out and "CIK 0000000001 10-K A-0" in out


# ---------------------------------------------------------------------------
# Embedder & float16 math tests
# ---------------------------------------------------------------------------


def test_pack_unpack_f16_unit_norm_and_cosine_similarity() -> None:
    v1 = pack_f16([3.0, 4.0, 0.0, 0.0])
    v2 = pack_f16([6.0, 8.0, 0.0, 0.0])
    v_orth = pack_f16([0.0, 0.0, 1.0, 0.0])

    assert len(v1) == 8  # 4 floats * 2 bytes
    unpacked = unpack_f16(v1)
    norm = math.sqrt(sum(x * x for x in unpacked))
    assert math.isclose(norm, 1.0, rel_tol=1e-2)
    assert math.isclose(cosine_similarity(v1, v2), 1.0, abs_tol=1e-2)
    assert math.isclose(cosine_similarity(v1, v_orth), 0.0, abs_tol=1e-3)
    assert batch_cosine_similarities(v1, [v2, v_orth, b""])[0] > 0.99
    assert batch_cosine_similarities(v1, [v2, v_orth, b""])[2] == 0.0

    with pytest.raises(ValueError):
        cosine_similarity(v1, pack_f16([1.0, 0.0]))


def test_get_embedder_selection_and_noop_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ALPHADECK_EMBEDDING_PROVIDER", raising=False)
    monkeypatch.delenv("VOYAGE_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    e_none = get_embedder()
    assert isinstance(e_none, NoOpEmbedder)
    assert e_none.embed_documents(["hello"]) == []
    assert e_none.embed_query("hello") == b""

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    assert isinstance(get_embedder(), OpenAIEmbedder)

    monkeypatch.setenv("VOYAGE_API_KEY", "pa-test")
    assert isinstance(get_embedder(), VoyageEmbedder)

    assert isinstance(get_embedder("none"), NoOpEmbedder)

    # Explicit provider without key fails open cleanly (no exception).
    v_no_key = VoyageEmbedder(api_key="")
    assert v_no_key.embed_documents(["abc"]) == [b""]
    assert v_no_key.embed_query("abc") == b""


def test_a_call_that_gives_no_vectors_is_told_to_an_open_watch(monkeypatch) -> None:
    import httpx

    def down(*args, **kwargs):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(httpx, "Client", down)
    voyage = VoyageEmbedder(api_key="k", model_name="v")
    with watch_failures() as failed:
        assert voyage.embed_query("abc") == b""
        assert OpenAIEmbedder(api_key="k", model_name="o").embed_documents(["a", "b"]) == [b"", b""]
        assert VoyageEmbedder(api_key="", model_name="no-key").embed_query("abc") == b""
        assert NoOpEmbedder().embed_query("abc") == b""  # no provider set up: nothing failed
        assert voyage.embed_query("  ") == b""
    assert failed == ["v", "o", "no-key"]
    voyage.embed_query("abc")  # outside the watch
    assert len(failed) == 3


# ---------------------------------------------------------------------------
# Hybrid search RRF + watermark cache tests
# ---------------------------------------------------------------------------


def test_fuse_rrf_combines_fts_and_semantic_and_dedups_per_security() -> None:
    s1, s2, s3 = uuid4(), uuid4(), uuid4()
    fts = [
        _ChunkHit(
            s1,
            "item1",
            "Alpha builds transformers for data centers.",
            "u1",
            date(2026, 2, 1),
            "10-K",
            0.9,
        ),
        _ChunkHit(
            s1,
            "segment",
            "Alpha segment 2 also mentions transformers.",
            "u1",
            date(2026, 2, 1),
            "10-K",
            0.5,
        ),
        _ChunkHit(s2, "item1", "Beta builds switchgear.", "u2", date(2026, 2, 2), "10-K", 0.4),
    ]
    sem = [
        _ChunkHit(s2, "item1", "Beta builds switchgear.", "u2", date(2026, 2, 2), "10-K", 0.95),
        _ChunkHit(
            s3, "item1", "Gamma builds substation relays.", "u3", date(2026, 2, 3), "20-F", 0.85
        ),
    ]

    merged = fuse_rrf(fts, sem, query_text="transformers switchgear", limit=10)
    assert len(merged) == 3
    # s2 appeared in BOTH rankers (fts_rank=2, sem_rank=1) -> highest RRF score!
    assert merged[0].security_id == s2
    assert merged[0].fts_rank == 2
    assert merged[0].semantic_rank == 1
    expected_s2 = 1.0 / (RRF_K + 2) + 1.0 / (RRF_K + 1)
    assert math.isclose(merged[0].score, expected_s2, rel_tol=1e-9)

    # Pure FTS mode when semantic is empty.
    fts_only = fuse_rrf(fts, [], query_text="transformers", limit=10)
    assert [m.security_id for m in fts_only] == [s1, s2]
    assert all(m.semantic_rank is None for m in fts_only)


def test_hybrid_search_uses_watermark_cache_and_refreshes_on_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_embedding_cache()
    sid_a, sid_b = uuid4(), uuid4()
    load_calls = 0

    class _StubEmbedder:
        model_name = "stub-v1"
        dim = 4

        def embed_documents(self, texts: list[str]) -> list[bytes]:
            return [pack_f16([1.0, 0.0, 0.0, 0.0]) for _ in texts]

        def embed_query(self, text: str) -> bytes:
            return pack_f16([1.0, 0.0, 0.0, 0.0])

    current_wm = CorpusWatermark(
        chunk_count=2,
        max_extracted_at=datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc),
        model_name="stub-v1",
    )

    def _fake_watermark(conn: Any, tenant_id: UUID, model_name: str) -> CorpusWatermark:
        return current_wm

    def _fake_load(conn: Any, tenant_id: UUID, model_name: str) -> tuple[Any, ...]:
        nonlocal load_calls
        load_calls += 1
        return (
            search_mod._CachedChunk(
                security_id=sid_a,
                section="item1",
                chunk_text="Alpha optical interconnects",
                source_url="https://sec.gov/a",
                filing_date=date(2026, 2, 10),
                form="10-K",
                embedding=pack_f16([1.0, 0.0, 0.0, 0.0]),
            ),
            search_mod._CachedChunk(
                security_id=sid_b,
                section="item1",
                chunk_text="Beta unrelated bakery",
                source_url="https://sec.gov/b",
                filing_date=date(2026, 2, 10),
                form="10-K",
                embedding=pack_f16([0.0, 1.0, 0.0, 0.0]),
            ),
        )

    monkeypatch.setattr(search_mod, "_fts_search", lambda *a, **kw: [])
    monkeypatch.setattr(search_mod, "_read_watermark", _fake_watermark)
    monkeypatch.setattr(search_mod, "_load_embedded_chunks", _fake_load)

    stub = _StubEmbedder()
    r1 = hybrid_search(object(), "optical interconnects", embedder=stub, limit=5)
    r2 = hybrid_search(object(), "optical interconnects", embedder=stub, limit=5)
    assert len(r1) == 1 and r1[0].security_id == sid_a
    assert len(r2) == 1 and load_calls == 1  # second call hit watermark cache

    # Advance watermark -> cache refreshes cleanly.
    current_wm = CorpusWatermark(
        chunk_count=3,
        max_extracted_at=datetime(2026, 3, 2, 12, 0, tzinfo=timezone.utc),
        model_name="stub-v1",
    )
    hybrid_search(object(), "optical interconnects", embedder=stub, limit=5)
    assert load_calls == 2
    clear_embedding_cache()


def test_business_corpus_cli_dry_run_default_and_no_forbidden_imports() -> None:
    args = corpus_cli.build_parser().parse_args(["--backfill", "--max-names", "25"])
    assert args.backfill is True
    assert args.apply is False
    assert args.max_names == 25

    corpus_root = Path(emb_mod.__file__).parent
    for py_file in list(corpus_root.glob("*.py")) + [Path(corpus_cli.__file__)]:
        src = py_file.read_text(encoding="utf-8")
        assert "date.today()" not in src
        assert "from llm" not in src and "import llm" not in src
        assert "from notify" not in src and "import notify" not in src


# ---------------------------------------------------------------------------
# What a hand run left out shows in its output
# ---------------------------------------------------------------------------


class _Conn:
    """A connection whose one read returns ``rows``."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def cursor(self) -> "_Conn":
        return self

    def __enter__(self) -> "_Conn":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, *args: object) -> None:
        return None

    def fetchall(self) -> list[dict[str, Any]]:
        return self.rows

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        return None


def test_daily_counts_each_day_of_the_window(monkeypatch: pytest.MonkeyPatch) -> None:
    class _NoIndex(Exception):
        response = type("R", (), {"status_code": 403})()

    answers = {
        date(2026, 3, 1): _NoIndex(),
        date(2026, 3, 2): CacheMiss("not cached"),
        date(2026, 3, 3): RuntimeError("down"),
        date(2026, 3, 4): [],
    }

    def _fetch(client: Any, day: date, **kw: Any) -> list[Any]:
        got = answers[day]
        if isinstance(got, Exception):
            raise got
        return got

    monkeypatch.setattr(corpus_cli, "fetch_daily_index", _fetch)
    result = corpus_cli.CorpusRunResult(mode="daily", applied=False)
    assert corpus_cli._collect_daily_ciks(None, until=date(2026, 3, 4), days=4, result=result) == []
    assert "index days: 1 read, 1 with none posted, 1 not cached" in result.summary
    assert len(result.errors) == 1 and result.errors[0].startswith("2026-03-03")


def test_daily_counts_unlisted_filers_and_the_names_max_names_cut(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ciks = [f"000999000{i}" for i in range(5)]
    asked: list[str] = []

    def _extract(client: Any, cik: str, **kw: Any) -> Any:
        asked.append(cik)
        raise CacheMiss("not cached")

    monkeypatch.setattr(corpus_cli, "_collect_daily_ciks", lambda *a, **kw: ciks)
    monkeypatch.setattr(
        corpus_cli.master, "ids_for_ciks", lambda conn, c, **kw: {x: uuid4() for x in ciks[1:]}
    )
    monkeypatch.setattr(corpus_cli, "extract_profile_for_cik", _extract)
    result = corpus_cli.run_corpus_ingest(
        _Conn([]), mode="daily", max_names=3, edgar_client=EdgarClient(allow_live=False)
    )
    assert asked == ciks[1:4]  # what is selected does not change
    assert (result.ciks_not_listed, result.names_cut) == (1, 1)
    assert "1 filers with no company-list entry · 1 names cut by --max-names" in result.summary
    assert result.errors == []  # neither is an error: the exit code stays 0


@pytest.mark.parametrize("blobs,lost", [([], 3), ([b"", b"x", b""], 2), ([b"x"] * 3, 0)])
def test_embed_only_counts_the_chunks_left_without_a_vector(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    blobs: list[bytes],
    lost: int,
) -> None:
    class _Partial(NoOpEmbedder):
        model_name = "stub-v1"

        def embed_documents(self, texts: list[str]) -> list[bytes]:
            return blobs

    rows = [{"id": uuid4(), "security_id": uuid4(), "chunk_text": "t"} for _ in range(3)]
    monkeypatch.setattr(corpus_cli, "connect", lambda: _Conn(rows))
    monkeypatch.setattr(corpus_cli, "get_embedder", _Partial)
    assert corpus_cli.main(["--embed-only"]) == (1 if lost else 0)
    out = capsys.readouterr().out
    assert f"({3 - lost} embedded)" in out
    assert (f"ERROR: {lost} chunk(s) not embedded" in out) is bool(lost)


def test_embed_only_with_no_provider_says_nothing_was_tried(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(corpus_cli, "connect", lambda: _Conn([]))
    monkeypatch.setattr(corpus_cli, "get_embedder", NoOpEmbedder)
    assert corpus_cli.main(["--embed-only"]) == 0
    assert "no embedding provider set: nothing embedded" in capsys.readouterr().out
