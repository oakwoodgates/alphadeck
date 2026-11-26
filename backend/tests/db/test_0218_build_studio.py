"""Migration 0218 (Clean-Slate Thesis Build Studio) + scopes, cutover, corpus, terms, and draft jobs.

Covers:
- Pure checks: every table in ``0218_build_studio.sql`` is registered in ``domain.scopes.SCOPE_OF``
  and ``pipeline.v2_cutover.CUTOVER_ACTION`` and matches ``test_scopes.py``'s table-parser regex.
- DB checks: ``fact_security_lifecycle`` ``no_update`` trigger, generated ``tsvector`` FTS +
  ``corpus_repo`` tenant enforcement, idempotent lossless backfill from ``thesis.term_set`` /
  ``basket_member`` / ``thesis_exclusion``, ``term_repo`` dual-write to ``thesis.term_set``, and
  ``draft_job_repo`` lifecycle.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timezone

import psycopg
import pytest

from db.migrate import MIGRATIONS_DIR
from domain.enums import Authorship, TermTier
from domain.scopes import DATA_TENANT_ID, SCOPE_OF, Scope
from domain.thesis import BasketMember, ExcludedName, Segment, TermSetEntry, Thesis
from pipeline.v2_cutover import CUTOVER_ACTION
from repositories import corpus_repo, draft_job_repo, term_repo, thesis_repo
from tests.workspaces import new_workspace

_MIGRATION_0218 = MIGRATIONS_DIR / "0218_build_studio.sql"
_DATA_TABLES = frozenset(
    {
        "security_business_profile",
        "security_business_chunk",
        "fact_security_lifecycle",
    }
)
_WORKSPACE_TABLES = frozenset(
    {
        "thesis_term",
        "thesis_candidate",
        "thesis_playbook",
        "thesis_playbook_card",
        "draft_job",
    }
)
_ALL_0218_TABLES = _DATA_TABLES | _WORKSPACE_TABLES

W = uuid.UUID("00000000-0000-0000-0000-000000000218")
V = uuid.UUID("00000000-0000-0000-0000-000000000219")


# --- pure checks ---------------------------------------------------------------------------------------------


def test_0218_tables_registered_in_scopes_and_cutover():
    sql = re.sub(r"--[^\n]*", "", _MIGRATION_0218.read_text(encoding="utf-8"))
    parsed = {
        m.group(1).lower()
        for m in re.finditer(
            r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(\w+)\s*\((.*?)\n\s*\)\s*;",
            sql,
            re.S | re.I,
        )
        if re.search(r"\btenant_id\b", m.group(2))
    }
    assert parsed == _ALL_0218_TABLES
    for table in _DATA_TABLES:
        assert SCOPE_OF[table] is Scope.DATA, table
        assert CUTOVER_ACTION[table] == "keep", table
    for table in _WORKSPACE_TABLES:
        assert SCOPE_OF[table] is Scope.WORKSPACE, table
        assert CUTOVER_ACTION[table] == "keep", table


# --- DB checks -----------------------------------------------------------------------------------------------


def _make_security(db, ticker: str, cik: str, name: str) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, name, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, ticker, cik, name, date(2025, 1, 1)),
        )
    return sid


def test_corpus_repo_enforces_data_tenant_and_roundtrips(db):
    new_workspace(db, "build studio W", workspace_id=W)
    sid = _make_security(db, "NUKX", "0001000001", "Nukx SMR Corp")

    with pytest.raises(ValueError, match="platform data"):
        corpus_repo.upsert_profile(
            db,
            security_id=sid,
            cik="0001000001",
            form="10-K",
            filing_accession="0001000001-26-000001",
            filing_date=date(2026, 2, 20),
            source_url="https://www.sec.gov/Archives/edgar/data/1000001/10k.htm",
            item1_text="We design small modular nuclear reactors.",
            tenant_id=W,
        )

    profile = corpus_repo.upsert_profile(
        db,
        security_id=sid,
        cik="0001000001",
        form="10-K",
        filing_accession="0001000001-26-000001",
        filing_date=date(2026, 2, 20),
        source_url="https://www.sec.gov/Archives/edgar/data/1000001/10k.htm",
        item1_text="We design small modular nuclear reactors and HALEU fuel assemblies.",
        segment_text="Reactor Systems represented 82% of total revenue.",
    )
    assert corpus_repo.get_profile(db, sid) == profile
    assert corpus_repo.latest_profiles_for_securities(db, [sid]) == {sid: profile}

    vec = b"\x00\x3c" * 4
    chunks = corpus_repo.replace_chunks(
        db,
        profile.id,
        security_id=sid,
        chunks=[
            corpus_repo.ChunkInput(
                section="item1",
                chunk_idx=0,
                chunk_text="Small modular nuclear reactors powered by HALEU fuel.",
                embedding=vec,
                embedding_model="voyage-finance-2",
                embedding_dim=4,
            ),
            corpus_repo.ChunkInput(
                section="segment",
                chunk_idx=0,
                chunk_text="Reactor Systems segment generated 82% of revenue.",
            ),
        ],
    )
    assert len(chunks) == 2

    wm = corpus_repo.corpus_watermark(db)
    assert wm.profile_count >= 1
    assert wm.chunk_count >= 2
    assert wm.embedded_chunk_count >= 1
    assert wm.max_extracted_at is not None

    wm_model = corpus_repo.corpus_watermark(db, model_name="voyage-finance-2")
    assert wm_model.embedded_chunk_count == 1
    assert wm_model.chunk_count == 1
    assert wm_model.model_name == "voyage-finance-2"
    assert corpus_repo.embedding_watermark(db, model_name="voyage-finance-2") == wm_model
    assert corpus_repo.embedding_watermark(db, model_name="other-model").chunk_count == 0

    from corpus import search as corpus_search

    search_wm = corpus_search._read_watermark(db, DATA_TENANT_ID, "voyage-finance-2")
    assert search_wm.chunk_count == 1
    assert search_wm.model_name == "voyage-finance-2"
    assert search_wm.max_extracted_at is not None

    embedded = corpus_repo.load_all_chunk_embeddings(db, embedding_model="voyage-finance-2")
    assert len(embedded) == 1
    assert embedded[0].security_id == sid
    assert embedded[0].embedding == vec

    hits = corpus_repo.fts_search_chunks(db, "modular nuclear HALEU", limit=10)
    assert len(hits) == 1
    assert hits[0].security_id == sid
    assert hits[0].section == "item1"
    assert hits[0].rank > 0
    chunk_hit = corpus_search._row_to_hit(hits[0])
    assert chunk_hit.raw_score == pytest.approx(hits[0].rank)


def test_business_corpus_persist_unpacks_profile_id_clears_chunks_and_skips_no_filing(db):
    from corpus.embedder import NoOpEmbedder
    from corpus.extract_sections import ExtractedBusinessProfile
    from pipeline import business_corpus

    sid = _make_security(db, "CORP", "0001000099", "Corpus Persist Co")
    embedder = NoOpEmbedder()

    # 1. no_filing profile is skipped without writing to Postgres.
    no_filing = ExtractedBusinessProfile(
        cik="0001000099",
        form=None,
        filing_accession=None,
        filing_date=None,
        accepted_at=None,
        source_url=None,
        item1_text=None,
        segment_text=None,
        chunks=(),
        extract_status="no_filing",
    )
    pid_none, cnt_none = business_corpus._persist_profile_and_chunks(
        db, sid, no_filing, [], embedder
    )
    assert pid_none is None
    assert cnt_none == 0
    assert corpus_repo.get_profile(db, sid) is None

    # 2. Valid profile unpacks stored.id (UUID, not BusinessProfile) and writes chunks cleanly.
    ok_profile = ExtractedBusinessProfile(
        cik="0001000099",
        form="10-K",
        filing_accession="0001000099-26-000001",
        filing_date=date(2026, 2, 15),
        accepted_at=None,
        source_url="https://www.sec.gov/Archives/edgar/data/1000099/10k.htm",
        item1_text="We build solid-state grid switchgear.",
        segment_text=None,
        chunks=(("item1", 0, "We build solid-state grid switchgear."),),
        extract_status="ok",
    )
    pid, written = business_corpus._persist_profile_and_chunks(db, sid, ok_profile, [], embedder)
    assert isinstance(pid, uuid.UUID)
    assert written == 1

    # 3. Re-persisting the same accession with empty chunks (e.g. section_not_found) clears stale chunks.
    cleared_profile = ExtractedBusinessProfile(
        cik="0001000099",
        form="10-K",
        filing_accession="0001000099-26-000001",
        filing_date=date(2026, 2, 15),
        accepted_at=None,
        source_url="https://www.sec.gov/Archives/edgar/data/1000099/10k.htm",
        item1_text=None,
        segment_text=None,
        chunks=(),
        extract_status="section_not_found",
    )
    pid2, written2 = business_corpus._persist_profile_and_chunks(
        db, sid, cleared_profile, [], embedder
    )
    assert pid2 == pid
    assert written2 == 0
    with db.cursor() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM security_business_chunk WHERE profile_id = %s",
            (pid,),
        )
        assert cur.fetchone()["n"] == 0


def test_fact_security_lifecycle_append_only_trigger_and_idempotency(db):
    new_workspace(db, "build studio W", workspace_id=W)
    sid = _make_security(db, "BYE", "0001000002", "Delisted Inc")

    with pytest.raises(ValueError, match="platform data"):
        corpus_repo.record_lifecycle_event(
            db,
            security_id=sid,
            cik="0001000002",
            event_kind="delisting_form25",
            form="25-NSE",
            accession="0001000002-26-000010",
            source_ref="https://www.sec.gov/Archives/edgar/data/1000002/f25.htm",
            valid_from=date(2026, 4, 15),
            tenant_id=W,
        )

    ev = corpus_repo.record_lifecycle_event(
        db,
        security_id=sid,
        cik="0001000002",
        event_kind="delisting_form25",
        form="25-NSE",
        accession="0001000002-26-000010",
        source_ref="https://www.sec.gov/Archives/edgar/data/1000002/f25.htm",
        valid_from=date(2026, 4, 15),
        detail="Common stock delisted from NYSE",
    )
    assert ev is not None
    # Duplicate (tenant_id, security_id, event_kind, accession) is a clean no-op
    dup = corpus_repo.record_lifecycle_event(
        db,
        security_id=sid,
        cik="0001000002",
        event_kind="delisting_form25",
        form="25-NSE",
        accession="0001000002-26-000010",
        source_ref="https://www.sec.gov/Archives/edgar/data/1000002/f25.htm",
        valid_from=date(2026, 4, 15),
    )
    assert dup is None

    listed = corpus_repo.list_lifecycle_events_for_securities(db, [sid])
    assert [e.id for e in listed[sid]] == [ev.id]

    with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
        with db.transaction(), db.cursor() as cur:
            cur.execute(
                "UPDATE fact_security_lifecycle SET detail = 'rewritten' WHERE id = %s",
                (ev.id,),
            )


def test_0218_backfill_is_lossless_and_idempotent(db):
    new_workspace(db, "build studio W", workspace_id=W)
    sid_vote = _make_security(db, "VOTE", "0001000010", "Voting Corp")
    sid_ctx = _make_security(db, "CTXC", "0001000011", "Context Giant")
    sid_excl = _make_security(db, "NOPE", "0001000012", "Excluded Corp")

    tid = uuid.uuid4()
    thesis = Thesis(
        id=tid,
        tenant_id=W,
        name="Backfill Test Card",
        narrative="Testing lossless backfill",
        segments=[Segment(label="Reactors"), Segment(label="Fuel")],
        basket=[
            BasketMember(
                ticker="VOTE",
                role="developer",
                security_id=sid_vote,
                segment="Reactors",
                thesis_fit="Builds SMRs",
                surfaced_terms=["HALEU", "SMR"],
                authored_by=Authorship.OPERATOR_EDITED,
            ),
            BasketMember(
                ticker="VOTE",
                role="developer",
                security_id=sid_vote,
                segment="Fuel",
                thesis_fit="Builds SMRs",
                surfaced_terms=["enrichment"],
                authored_by=Authorship.OPERATOR_EDITED,
            ),
            BasketMember(
                ticker="CTXC",
                role="utility",
                security_id=sid_ctx,
                segment="Context",
                thesis_fit="Payer utility",
                authored_by=Authorship.SYSTEM_DRAFTED,
            ),
        ],
    )
    thesis_repo.upsert(db, thesis)
    thesis_repo.set_term_set(
        db,
        tid,
        [
            TermSetEntry(term="HALEU", tier=TermTier.SIGNAL, source="seed"),
            TermSetEntry(term="nuclear power", tier=TermTier.BROAD, source="keyword_gen"),
        ],
    )
    thesis_repo.set_exclusions(
        db,
        tid,
        [ExcludedName(security_id=sid_excl, ticker="NOPE", reason="too indirect")],
        tenant_id=W,
    )

    migration_sql = _MIGRATION_0218.read_text(encoding="utf-8")
    with db.cursor() as cur:
        cur.execute(migration_sql)
        cur.execute(migration_sql)  # second run must be an exact idempotent no-op

    terms = term_repo.list_terms(db, tid, W)
    assert [(t.term, t.tier, t.scope_segment) for t in terms] == [
        ("HALEU", TermTier.SIGNAL, None),
        ("nuclear power", TermTier.BROAD, None),
    ]

    with db.cursor() as cur:
        cur.execute(
            "SELECT * FROM thesis_candidate WHERE thesis_id = %s ORDER BY ticker",
            (tid,),
        )
        rows = {r["security_id"]: r for r in cur.fetchall()}

    assert set(rows) == {sid_vote, sid_ctx, sid_excl}
    assert rows[sid_vote]["state"] == "voting"
    assert rows[sid_vote]["triage_tier"] == 1
    assert rows[sid_vote]["seen_by_user"] is True
    assert rows[sid_vote]["proposed_segments"] == ["Reactors", "Fuel"]
    assert set(rows[sid_vote]["matched_terms"]) == {"HALEU", "SMR", "enrichment"}
    assert rows[sid_vote]["fit_summary"] == "Builds SMRs"

    assert rows[sid_ctx]["state"] == "silent"
    assert rows[sid_ctx]["proposed_segments"] == ["Context"]
    assert rows[sid_ctx]["seen_by_user"] is True

    assert rows[sid_excl]["state"] == "excluded"
    assert rows[sid_excl]["decision_reason"] == "too indirect"
    assert rows[sid_excl]["seen_by_user"] is True


def test_term_repo_dual_writes_term_set_and_preserves_probe_stats(db):
    new_workspace(db, "build studio W", workspace_id=W)
    new_workspace(db, "build studio V", workspace_id=V)
    tid = uuid.uuid4()
    thesis_repo.upsert(
        db,
        Thesis(
            id=tid,
            tenant_id=W,
            name="Term Sync Card",
            narrative="n",
            segments=[Segment(label="Reactors")],
        ),
    )

    stored = term_repo.replace_terms(
        db,
        tid,
        W,
        [
            term_repo.TermInput(term="HALEU", tier=TermTier.BROAD, scope_segment=None),
            term_repo.TermInput(term="haleu", tier=TermTier.SIGNAL, scope_segment="Reactors"),
            term_repo.TermInput(
                term="microreactor", tier=TermTier.SIGNAL, scope_segment="Reactors"
            ),
        ],
    )
    assert len(stored) == 3

    reloaded = thesis_repo.get(db, tid, workspace=W)
    assert reloaded is not None
    # Card-level union deduplicates case-insensitively and promotes signal over broad
    by_lower = {e.term.lower(): e.tier for e in reloaded.term_set}
    assert by_lower == {"haleu": TermTier.SIGNAL, "microreactor": TermTier.SIGNAL}

    probed_at = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    updated = term_repo.update_probe_stats(
        db,
        tid,
        W,
        [
            {
                "term": "HALEU",
                "hits": 24,
                "op_ratio": 0.91,
                "sample_tickers": ["LEU", "OKLO"],
                "probed_at": probed_at,
            }
        ],
    )
    assert updated == 2  # both card-wide and Reactors rows updated

    # Re-saving terms keeps probe stats on unchanged entries
    term_repo.replace_terms(
        db,
        tid,
        W,
        [
            term_repo.TermInput(term="HALEU", tier=TermTier.SIGNAL, scope_segment="Reactors"),
        ],
    )
    after = term_repo.list_terms(db, tid, W)
    assert len(after) == 1
    assert after[0].last_probe_hits == 24
    assert after[0].last_probe_sample_tickers == ["LEU", "OKLO"]

    # Cross-workspace isolation
    assert term_repo.list_terms(db, tid, V) == []
    with pytest.raises(LookupError):
        term_repo.replace_terms(db, tid, V, [])


def test_draft_job_repo_lifecycle_and_workspace_isolation(db):
    new_workspace(db, "build studio W", workspace_id=W)
    new_workspace(db, "build studio V", workspace_id=V)
    tid = uuid.uuid4()
    thesis_repo.upsert(db, Thesis(id=tid, tenant_id=W, name="Jobs Card", narrative="n"))

    job = draft_job_repo.create_job(
        db,
        thesis_id=tid,
        workspace=W,
        job_kind="blueprint",
        stage="web_search",
        progress_json={"step": 1},
    )
    assert job.status == "running"
    assert draft_job_repo.active_job_for_thesis(db, tid, workspace=W, job_kind="blueprint") == job
    assert draft_job_repo.get_job(db, job.job_id, workspace=V) is None

    progressed = draft_job_repo.update_progress(
        db, job.job_id, stage="probe_terms", progress_json={"terms_done": 4}
    )
    assert progressed is not None
    assert progressed.stage == "probe_terms"
    assert progressed.progress_json == {"step": 1, "terms_done": 4}

    done = draft_job_repo.complete_job(db, job.job_id, result_json={"links": 3})
    assert done is not None
    assert done.status == "done"
    assert done.result_json == {"links": 3}
    assert done.finished_at is not None
    assert draft_job_repo.active_job_for_thesis(db, tid, workspace=W) is None

    job2 = draft_job_repo.create_job(db, thesis_id=tid, workspace=W, job_kind="discovery")
    failed = draft_job_repo.fail_job(
        db,
        job2.job_id,
        error="Discovery timed out.",
        error_ref="ERR-123",
        error_detail="EFTS 503",
        stage="efts",
    )
    assert failed is not None
    assert failed.status == "failed"
    assert failed.error == "Discovery timed out."
    assert failed.error_ref == "ERR-123"
    assert failed.finished_at is not None

    # Stale running job is ignored by TTL-gated active lookup and reaped to 'failed'.
    stale = draft_job_repo.create_job(db, thesis_id=tid, workspace=W, job_kind="discovery")
    fresh = draft_job_repo.create_job(db, thesis_id=tid, workspace=W, job_kind="probe")
    with db.cursor() as cur:
        cur.execute(
            "UPDATE draft_job SET updated_at = now() - interval '2000 seconds' WHERE job_id = %s",
            (stale.job_id,),
        )
    assert (
        draft_job_repo.active_job_for_thesis(
            db, tid, workspace=W, job_kind="discovery", running_ttl_s=900.0
        )
        is None
    )
    reaped = draft_job_repo.reap_stale_jobs(db, running_ttl_s=900.0, workspace=W)
    assert reaped == 1
    reaped_row = draft_job_repo.get_job(db, stale.job_id, workspace=W)
    assert reaped_row is not None
    assert reaped_row.status == "failed"
    assert reaped_row.error == "draft job timed out or interrupted by restart"
    assert reaped_row.finished_at is not None
    fresh_row = draft_job_repo.get_job(db, fresh.job_id, workspace=W)
    assert fresh_row is not None and fresh_row.status == "running"
