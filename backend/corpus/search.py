"""Hybrid SEC Business-Description Corpus search: Postgres FTS + exact cosine RRF.

Combines Postgres ``ts_rank_cd`` full-text search with exact cosine similarity over
cached float16 ``BYTEA`` chunk embeddings using Reciprocal Rank Fusion (``1 / (60 + rank)``),
aggregating to the single best-matching chunk per ``security_id``.

Cache discipline: the lazy in-process embedding cache is keyed strictly by a dedicated
corpus watermark ``(tenant_id, chunk_count, max_extracted_at, model_name)`` read from
``corpus_repo`` (or ``security_business_chunk`` / ``security_business_profile``) — NEVER
by ``security_change``. Degrades cleanly to pure FTS mode when embeddings are empty or
``NoOpEmbedder`` is active.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID

from corpus.embedder import Embedder, batch_cosine_similarities, get_embedder
from domain.scopes import DATA_TENANT_ID

RRF_K = 60
_EXCERPT_MAX_CHARS = 320


@dataclass(frozen=True)
class CorpusMatch:
    """One company matched by hybrid (FTS + semantic) SEC business-corpus search."""

    security_id: UUID
    score: float
    fts_rank: int | None
    semantic_rank: int | None
    matched_section: str
    matched_excerpt: str
    source_url: str
    filing_date: date | None
    form: str | None


@dataclass(frozen=True)
class _CachedChunk:
    security_id: UUID
    section: str
    chunk_text: str
    source_url: str
    filing_date: date | None
    form: str | None
    embedding: bytes


@dataclass(frozen=True)
class CorpusWatermark:
    """Dedicated corpus cache watermark (never ``security_change``)."""

    chunk_count: int
    max_extracted_at: datetime | None
    model_name: str


class _EmbeddingMatrixCache:
    """Thread-safe lazy in-process cache of active corpus chunk embeddings keyed by watermark."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[tuple[UUID, str], tuple[CorpusWatermark, tuple[_CachedChunk, ...]]] = {}

    def get_if_fresh(
        self, tenant_id: UUID, watermark: CorpusWatermark
    ) -> tuple[_CachedChunk, ...] | None:
        with self._lock:
            hit = self._entries.get((tenant_id, watermark.model_name))
            if hit is not None and hit[0] == watermark:
                return hit[1]
            return None

    def put(
        self,
        tenant_id: UUID,
        watermark: CorpusWatermark,
        chunks: tuple[_CachedChunk, ...],
    ) -> None:
        with self._lock:
            self._entries[(tenant_id, watermark.model_name)] = (watermark, chunks)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


_EMBEDDING_CACHE = _EmbeddingMatrixCache()


def clear_embedding_cache() -> None:
    """Clear the in-process corpus embedding cache (primarily for tests)."""
    _EMBEDDING_CACHE.clear()


def _load_corpus_repo() -> Any | None:
    try:
        from repositories import corpus_repo

        return corpus_repo
    except ImportError:
        return None


def _read_watermark(conn: Any, tenant_id: UUID, model_name: str) -> CorpusWatermark:
    repo = _load_corpus_repo()
    if repo is not None:
        for fn_name in ("embedding_watermark", "corpus_watermark", "get_watermark"):
            fn = getattr(repo, fn_name, None)
            if fn is not None:
                raw = fn(conn, model_name=model_name, tenant_id=tenant_id)
                if isinstance(raw, CorpusWatermark):
                    return raw
                if isinstance(raw, tuple) and len(raw) == 3:
                    return CorpusWatermark(
                        chunk_count=int(raw[0]),
                        max_extracted_at=raw[1],
                        model_name=str(raw[2]),
                    )
                if isinstance(raw, dict):
                    return CorpusWatermark(
                        chunk_count=int(raw.get("chunk_count") or 0),
                        max_extracted_at=raw.get("max_extracted_at"),
                        model_name=str(raw.get("model_name") or model_name),
                    )
                if hasattr(raw, "max_extracted_at") and (
                    hasattr(raw, "embedded_chunk_count") or hasattr(raw, "chunk_count")
                ):
                    cnt = getattr(raw, "embedded_chunk_count", None)
                    if cnt is None:
                        cnt = getattr(raw, "chunk_count", 0)
                    return CorpusWatermark(
                        chunk_count=int(cnt or 0),
                        max_extracted_at=getattr(raw, "max_extracted_at", None),
                        model_name=str(getattr(raw, "model_name", None) or model_name),
                    )

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT count(c.id) AS chunk_count, max(p.extracted_at) AS max_extracted_at
            FROM security_business_chunk c
            JOIN security_business_profile p ON p.id = c.profile_id
            WHERE c.tenant_id = %s
              AND p.tenant_id = %s
              AND c.embedding IS NOT NULL
              AND c.embedding_model = %s
            """,
            (tenant_id, tenant_id, model_name),
        )
        row = cur.fetchone()
    if row is None:
        return CorpusWatermark(chunk_count=0, max_extracted_at=None, model_name=model_name)
    if isinstance(row, dict):
        return CorpusWatermark(
            chunk_count=int(row.get("chunk_count") or 0),
            max_extracted_at=row.get("max_extracted_at"),
            model_name=model_name,
        )
    return CorpusWatermark(
        chunk_count=int(row[0] or 0),
        max_extracted_at=row[1],
        model_name=model_name,
    )


def _row_to_cached_chunk(row: Any) -> _CachedChunk | None:
    if isinstance(row, _CachedChunk):
        return row
    get = row.get if isinstance(row, dict) else lambda k, d=None: getattr(row, k, d)
    emb = get("embedding")
    if not emb:
        return None
    return _CachedChunk(
        security_id=get("security_id"),
        section=str(get("section") or "item1"),
        chunk_text=str(get("chunk_text") or ""),
        source_url=str(get("source_url") or ""),
        filing_date=get("filing_date"),
        form=get("form"),
        embedding=bytes(emb),
    )


def _load_embedded_chunks(conn: Any, tenant_id: UUID, model_name: str) -> tuple[_CachedChunk, ...]:
    repo = _load_corpus_repo()
    if repo is not None:
        for fn_name in ("list_embedded_chunks", "load_embedded_chunks", "get_embedded_chunks"):
            fn = getattr(repo, fn_name, None)
            if fn is not None:
                rows = fn(conn, model_name=model_name, tenant_id=tenant_id)
                parsed = [c for r in rows if (c := _row_to_cached_chunk(r)) is not None]
                return tuple(parsed)

    with conn.cursor() as cur:
        cur.execute(
            """
            WITH latest_profiles AS (
                SELECT DISTINCT ON (security_id) id, source_url, filing_date, form
                FROM security_business_profile
                WHERE tenant_id = %s AND extract_status = 'ok'
                ORDER BY security_id, filing_date DESC, extracted_at DESC, id DESC
            )
            SELECT c.security_id, c.section, c.chunk_text, c.embedding,
                   lp.source_url, lp.filing_date, lp.form
            FROM security_business_chunk c
            JOIN latest_profiles lp ON lp.id = c.profile_id
            WHERE c.tenant_id = %s
              AND c.embedding IS NOT NULL
              AND c.embedding_model = %s
            ORDER BY c.security_id, c.section, c.chunk_idx
            """,
            (tenant_id, tenant_id, model_name),
        )
        rows = cur.fetchall()
    parsed = [c for r in rows if (c := _row_to_cached_chunk(r)) is not None]
    return tuple(parsed)


def _get_cached_chunks(conn: Any, tenant_id: UUID, model_name: str) -> tuple[_CachedChunk, ...]:
    watermark = _read_watermark(conn, tenant_id, model_name)
    if watermark.chunk_count == 0:
        return ()
    cached = _EMBEDDING_CACHE.get_if_fresh(tenant_id, watermark)
    if cached is not None:
        return cached
    chunks = _load_embedded_chunks(conn, tenant_id, model_name)
    _EMBEDDING_CACHE.put(tenant_id, watermark, chunks)
    return chunks


@dataclass(frozen=True)
class _ChunkHit:
    security_id: UUID
    section: str
    chunk_text: str
    source_url: str
    filing_date: date | None
    form: str | None
    raw_score: float


def _fts_search(
    conn: Any,
    query_text: str,
    *,
    limit: int,
    tenant_id: UUID,
) -> list[_ChunkHit]:
    repo = _load_corpus_repo()
    if repo is not None:
        for fn_name in ("fts_search_chunks", "search_chunks_fts"):
            fn = getattr(repo, fn_name, None)
            if fn is not None:
                rows = fn(conn, query_text, limit=limit, tenant_id=tenant_id)
                return [_row_to_hit(r) for r in rows]

    with conn.cursor() as cur:
        cur.execute(
            """
            WITH q AS (
                SELECT websearch_to_tsquery('english', %s) AS tsq
            )
            SELECT c.security_id, c.section, c.chunk_text,
                   p.source_url, p.filing_date, p.form,
                   ts_rank_cd(c.chunk_tsv, q.tsq) AS rank_score
            FROM security_business_chunk c
            JOIN security_business_profile p ON p.id = c.profile_id
            CROSS JOIN q
            WHERE c.tenant_id = %s
              AND p.tenant_id = %s
              AND c.chunk_tsv @@ q.tsq
            ORDER BY rank_score DESC, c.security_id, c.chunk_idx
            LIMIT %s
            """,
            (query_text, tenant_id, tenant_id, limit),
        )
        rows = cur.fetchall()
    return [_row_to_hit(r) for r in rows]


def _row_to_hit(row: Any) -> _ChunkHit:
    if isinstance(row, _ChunkHit):
        return row
    get = row.get if isinstance(row, dict) else lambda k, d=None: getattr(row, k, d)
    raw_val = get("rank_score")
    if raw_val is None:
        raw_val = get("rank")
    if raw_val is None:
        raw_val = get("score")
    return _ChunkHit(
        security_id=get("security_id"),
        section=str(get("section") or "item1"),
        chunk_text=str(get("chunk_text") or ""),
        source_url=str(get("source_url") or ""),
        filing_date=get("filing_date"),
        form=get("form"),
        raw_score=float(raw_val or 0.0),
    )


def _semantic_search(
    conn: Any,
    query_text: str,
    embedder: Embedder,
    *,
    limit: int,
    tenant_id: UUID,
) -> list[_ChunkHit]:
    if not embedder.model_name or embedder.model_name == "none":
        return []
    query_vec = embedder.embed_query(query_text)
    if not query_vec:
        return []
    chunks = _get_cached_chunks(conn, tenant_id, embedder.model_name)
    if not chunks:
        return []

    scores = batch_cosine_similarities(query_vec, [c.embedding for c in chunks])
    ranked = [
        _ChunkHit(
            security_id=chunk.security_id,
            section=chunk.section,
            chunk_text=chunk.chunk_text,
            source_url=chunk.source_url,
            filing_date=chunk.filing_date,
            form=chunk.form,
            raw_score=score,
        )
        for chunk, score in zip(chunks, scores)
        if score > 0.0
    ]
    ranked.sort(key=lambda h: (-h.raw_score, str(h.security_id), h.section))
    return ranked[:limit]


def _make_excerpt(chunk_text: str, query_text: str, max_chars: int = _EXCERPT_MAX_CHARS) -> str:
    """Build a bounded, readable excerpt centered around the first query token match."""
    flat = re.sub(r"\s+", " ", chunk_text).strip()
    if len(flat) <= max_chars:
        return flat
    tokens = [t for t in re.findall(r"[A-Za-z0-9]{3,}", query_text.lower())]
    low = flat.lower()
    pos = -1
    for tok in tokens:
        idx = low.find(tok)
        if idx != -1:
            pos = idx
            break
    if pos == -1 or pos < max_chars // 2:
        return flat[:max_chars].rstrip() + "…"
    half = max_chars // 2
    start = max(0, pos - half)
    end = min(len(flat), start + max_chars)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(flat) else ""
    return f"{prefix}{flat[start:end].strip()}{suffix}"


def _dedup_best_per_security(hits: list[_ChunkHit]) -> list[_ChunkHit]:
    """Keep the highest-scoring chunk per ``security_id`` while preserving rank order."""
    seen: set[UUID] = set()
    out: list[_ChunkHit] = []
    for h in hits:
        if h.security_id in seen:
            continue
        seen.add(h.security_id)
        out.append(h)
    return out


def fuse_rrf(
    fts_hits: list[_ChunkHit],
    semantic_hits: list[_ChunkHit],
    *,
    query_text: str,
    limit: int = 50,
    rrf_k: int = RRF_K,
) -> list[CorpusMatch]:
    """Reciprocal Rank Fusion (``1 / (k + rank)``) aggregating to best chunk per ``security_id``."""
    fts_best = _dedup_best_per_security(fts_hits)
    sem_best = _dedup_best_per_security(semantic_hits)

    fts_by_sid: dict[UUID, tuple[int, _ChunkHit]] = {
        h.security_id: (rank, h) for rank, h in enumerate(fts_best, start=1)
    }
    sem_by_sid: dict[UUID, tuple[int, _ChunkHit]] = {
        h.security_id: (rank, h) for rank, h in enumerate(sem_best, start=1)
    }

    matches: list[CorpusMatch] = []
    for sid in set(fts_by_sid) | set(sem_by_sid):
        f_entry = fts_by_sid.get(sid)
        s_entry = sem_by_sid.get(sid)
        f_rank = f_entry[0] if f_entry is not None else None
        s_rank = s_entry[0] if s_entry is not None else None

        score = 0.0
        if f_rank is not None:
            score += 1.0 / (rrf_k + f_rank)
        if s_rank is not None:
            score += 1.0 / (rrf_k + s_rank)

        # Choose the winning chunk metadata: prefer the higher-ranked (smaller rank number) leg;
        # break ties toward FTS so exact keyword excerpts surface cleanly.
        if f_entry is not None and (s_entry is None or f_entry[0] <= s_entry[0]):
            winner = f_entry[1]
        else:
            assert s_entry is not None
            winner = s_entry[1]

        matches.append(
            CorpusMatch(
                security_id=sid,
                score=score,
                fts_rank=f_rank,
                semantic_rank=s_rank,
                matched_section=winner.section,
                matched_excerpt=_make_excerpt(winner.chunk_text, query_text),
                source_url=winner.source_url,
                filing_date=winner.filing_date,
                form=winner.form,
            )
        )

    matches.sort(key=lambda m: (-m.score, str(m.security_id)))
    return matches[: max(0, limit)]


def hybrid_search(
    conn: Any,
    query_text: str,
    *,
    embedder: Embedder | None = None,
    limit: int = 50,
    tenant_id: UUID = DATA_TENANT_ID,
) -> list[CorpusMatch]:
    """Search the local SEC business corpus using Postgres FTS + exact cosine similarity via RRF.

    Works cleanly in pure FTS mode when embeddings are empty or ``NoOpEmbedder`` is active.
    """
    cleaned = query_text.strip()
    if not cleaned or limit <= 0:
        return []

    candidate_pool = max(limit * 4, 200)
    fts_hits = _fts_search(conn, cleaned, limit=candidate_pool, tenant_id=tenant_id)
    active_embedder = embedder if embedder is not None else get_embedder()
    semantic_hits = _semantic_search(
        conn, cleaned, active_embedder, limit=candidate_pool, tenant_id=tenant_id
    )
    return fuse_rrf(fts_hits, semantic_hits, query_text=cleaned, limit=limit)


__all__ = [
    "RRF_K",
    "CorpusMatch",
    "CorpusWatermark",
    "clear_embedding_cache",
    "fuse_rrf",
    "hybrid_search",
]
