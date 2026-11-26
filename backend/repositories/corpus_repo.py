"""Shared DATA-scope repository for the local SEC business-description corpus and security lifecycle facts.

Tables owned (migration 0218, all ``Scope.DATA``):
- ``security_business_profile``: 10-K Item 1 / 20-F Item 4 / S-1 Business + Segment Footnote text.
- ``security_business_chunk``: overlapping chunks with ``tsvector`` FTS and optional float16 ``bytea`` embeddings.
- ``fact_security_lifecycle``: append-only corporate lifecycle events (``no_update`` trigger).

Every write enforces ``require_write_tenant(table, tenant_id)`` so DATA rows can only ever be written
under ``DATA_TENANT_ID``. Callers own the transaction (commit / rollback).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from typing import Any
from uuid import UUID

import psycopg
from pydantic import BaseModel

from domain.scopes import DATA_TENANT_ID, require_write_tenant

VALID_CHUNK_SECTIONS: frozenset[str] = frozenset({"item1", "segment"})
LIFECYCLE_EVENT_KINDS: frozenset[str] = frozenset(
    {
        "bankruptcy_8k",
        "delisting_form25",
        "deregistration_form15",
        "merger_close_8k",
        "feed_stopped",
    }
)

_PROFILE_COLS = (
    "id, tenant_id, security_id, cik, form, filing_accession, filing_date, accepted_at, "
    "source_url, item1_text, segment_text, extracted_at, extract_status"
)
_CHUNK_COLS = (
    "id, tenant_id, profile_id, security_id, section, chunk_idx, chunk_text, "
    "embedding, embedding_model, embedding_dim, created_at"
)


class BusinessProfile(BaseModel):
    """One extracted SEC business-description profile row."""

    id: UUID
    tenant_id: UUID
    security_id: UUID
    cik: str
    form: str
    filing_accession: str
    filing_date: date
    accepted_at: datetime | None = None
    source_url: str
    item1_text: str = ""
    segment_text: str | None = None
    extracted_at: datetime
    extract_status: str = "ok"


class ChunkInput(BaseModel):
    """Input shape for ``replace_chunks``."""

    section: str
    chunk_idx: int
    chunk_text: str
    embedding: bytes | None = None
    embedding_model: str | None = None
    embedding_dim: int | None = None


class BusinessChunk(BaseModel):
    """One stored ``security_business_chunk`` row."""

    id: UUID
    tenant_id: UUID
    profile_id: UUID
    security_id: UUID
    section: str
    chunk_idx: int
    chunk_text: str
    embedding: bytes | None = None
    embedding_model: str | None = None
    embedding_dim: int | None = None
    created_at: datetime


class ChunkEmbeddingRow(BaseModel):
    """Compact embedded chunk row for the in-process cosine search matrix."""

    chunk_id: UUID
    profile_id: UUID
    security_id: UUID
    section: str
    chunk_idx: int
    chunk_text: str
    embedding: bytes
    embedding_model: str | None = None
    embedding_dim: int | None = None


class FtsChunkHit(BaseModel):
    """One Postgres ``ts_rank_cd`` full-text search hit on ``security_business_chunk``."""

    chunk_id: UUID
    profile_id: UUID
    security_id: UUID
    section: str
    chunk_idx: int
    chunk_text: str
    rank: float
    form: str | None = None
    filing_date: date | None = None
    source_url: str | None = None


class CorpusWatermark(BaseModel):
    """Cache-invalidation watermark for the local business-description corpus."""

    max_extracted_at: datetime | None = None
    profile_count: int = 0
    chunk_count: int = 0
    embedded_chunk_count: int = 0
    model_name: str | None = None


class SecurityLifecycleEvent(BaseModel):
    """One append-only ``fact_security_lifecycle`` row."""

    id: UUID
    tenant_id: UUID
    security_id: UUID
    cik: str
    event_kind: str
    form: str
    accession: str
    source_ref: str
    detail: str | None = None
    valid_from: date
    accepted_at: datetime | None = None
    recorded_at: datetime


def _as_bytes(value: Any) -> bytes | None:
    if value is None:
        return None
    return bytes(value)


def _row_to_chunk(row: Mapping[str, Any]) -> BusinessChunk:
    data = dict(row)
    data["embedding"] = _as_bytes(data.get("embedding"))
    return BusinessChunk(**data)


def upsert_profile(
    conn: psycopg.Connection,
    *,
    security_id: UUID,
    cik: str,
    form: str,
    filing_accession: str,
    filing_date: date,
    source_url: str,
    item1_text: str = "",
    segment_text: str | None = None,
    accepted_at: datetime | None = None,
    extract_status: str = "ok",
    tenant_id: UUID = DATA_TENANT_ID,
) -> BusinessProfile:
    """Insert or refresh one ``security_business_profile`` row (keyed by ``(tenant_id, security_id, filing_accession)``)."""
    require_write_tenant("security_business_profile", tenant_id)
    with conn.cursor() as cur:
        cur.execute(
            f"""
            INSERT INTO security_business_profile (
                tenant_id, security_id, cik, form, filing_accession, filing_date,
                accepted_at, source_url, item1_text, segment_text, extract_status
            )
            VALUES (
                %(tenant_id)s, %(security_id)s, %(cik)s, %(form)s, %(filing_accession)s, %(filing_date)s,
                %(accepted_at)s, %(source_url)s, %(item1_text)s, %(segment_text)s, %(extract_status)s
            )
            ON CONFLICT (tenant_id, security_id, filing_accession) DO UPDATE SET
                cik = EXCLUDED.cik,
                form = EXCLUDED.form,
                filing_date = EXCLUDED.filing_date,
                accepted_at = EXCLUDED.accepted_at,
                source_url = EXCLUDED.source_url,
                item1_text = EXCLUDED.item1_text,
                segment_text = EXCLUDED.segment_text,
                extract_status = EXCLUDED.extract_status,
                extracted_at = now()
            RETURNING {_PROFILE_COLS}
            """,  # noqa: S608 — module constant column list
            {
                "tenant_id": tenant_id,
                "security_id": security_id,
                "cik": cik.strip(),
                "form": form.strip(),
                "filing_accession": filing_accession.strip(),
                "filing_date": filing_date,
                "accepted_at": accepted_at,
                "source_url": source_url.strip(),
                "item1_text": item1_text or "",
                "segment_text": segment_text,
                "extract_status": extract_status.strip() or "ok",
            },
        )
        return BusinessProfile(**cur.fetchone())


def replace_chunks(
    conn: psycopg.Connection,
    profile_id: UUID,
    *,
    security_id: UUID,
    chunks: Sequence[ChunkInput | Mapping[str, Any]],
    tenant_id: UUID = DATA_TENANT_ID,
) -> list[BusinessChunk]:
    """Atomically replace all ``security_business_chunk`` rows for ``profile_id``."""
    require_write_tenant("security_business_chunk", tenant_id)
    normalized: list[ChunkInput] = []
    for item in chunks:
        chunk = item if isinstance(item, ChunkInput) else ChunkInput(**dict(item))
        if chunk.section not in VALID_CHUNK_SECTIONS:
            raise ValueError(
                f"chunk section must be one of {sorted(VALID_CHUNK_SECTIONS)}, got {chunk.section!r}"
            )
        normalized.append(chunk)

    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM security_business_chunk WHERE tenant_id = %s AND profile_id = %s",
            (tenant_id, profile_id),
        )
        stored: list[BusinessChunk] = []
        for chunk in normalized:
            cur.execute(
                f"""
                INSERT INTO security_business_chunk (
                    tenant_id, profile_id, security_id, section, chunk_idx, chunk_text,
                    embedding, embedding_model, embedding_dim
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING {_CHUNK_COLS}
                """,  # noqa: S608 — module constant column list
                (
                    tenant_id,
                    profile_id,
                    security_id,
                    chunk.section,
                    chunk.chunk_idx,
                    chunk.chunk_text,
                    chunk.embedding,
                    chunk.embedding_model,
                    chunk.embedding_dim,
                ),
            )
            stored.append(_row_to_chunk(cur.fetchone()))
        return stored


def latest_profiles_for_securities(
    conn: psycopg.Connection,
    security_ids: Iterable[UUID],
    *,
    tenant_id: UUID = DATA_TENANT_ID,
) -> dict[UUID, BusinessProfile]:
    """Latest ``security_business_profile`` row per security (by ``filing_date DESC, extracted_at DESC``)."""
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT DISTINCT ON (security_id) {_PROFILE_COLS}
            FROM security_business_profile
            WHERE tenant_id = %s AND security_id = ANY(%s)
            ORDER BY security_id, filing_date DESC, extracted_at DESC, id DESC
            """,  # noqa: S608 — module constant column list
            (tenant_id, ids),
        )
        return {r["security_id"]: BusinessProfile(**r) for r in cur.fetchall()}


def get_profile(
    conn: psycopg.Connection,
    security_id: UUID,
    *,
    filing_accession: str | None = None,
    tenant_id: UUID = DATA_TENANT_ID,
) -> BusinessProfile | None:
    """Return one ``security_business_profile`` (specific accession if given, else the latest)."""
    with conn.cursor() as cur:
        if filing_accession is not None:
            cur.execute(
                f"""
                SELECT {_PROFILE_COLS}
                FROM security_business_profile
                WHERE tenant_id = %s AND security_id = %s AND filing_accession = %s
                """,  # noqa: S608 — module constant column list
                (tenant_id, security_id, filing_accession),
            )
        else:
            cur.execute(
                f"""
                SELECT {_PROFILE_COLS}
                FROM security_business_profile
                WHERE tenant_id = %s AND security_id = %s
                ORDER BY filing_date DESC, extracted_at DESC, id DESC
                LIMIT 1
                """,  # noqa: S608 — module constant column list
                (tenant_id, security_id),
            )
        row = cur.fetchone()
    return BusinessProfile(**row) if row is not None else None


def embedding_watermark(
    conn: psycopg.Connection,
    *,
    model_name: str,
    tenant_id: UUID = DATA_TENANT_ID,
) -> CorpusWatermark:
    """Return the embedding-specific corpus freshness watermark filtered to ``model_name``."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                max(p.extracted_at) AS max_extracted_at,
                count(DISTINCT p.id) AS profile_count,
                count(c.id) AS chunk_count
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
    cnt = int(row["chunk_count"]) if row and row["chunk_count"] is not None else 0
    return CorpusWatermark(
        max_extracted_at=row["max_extracted_at"] if row else None,
        profile_count=int(row["profile_count"]) if row and row["profile_count"] is not None else 0,
        chunk_count=cnt,
        embedded_chunk_count=cnt,
        model_name=model_name,
    )


def corpus_watermark(
    conn: psycopg.Connection,
    *,
    model_name: str | None = None,
    tenant_id: UUID = DATA_TENANT_ID,
) -> CorpusWatermark:
    """Return the corpus freshness watermark (``max_extracted_at`` + profile/chunk counts).

    When ``model_name`` is supplied, filters to chunks embedded by that model via ``embedding_watermark``.
    """
    if model_name is not None:
        return embedding_watermark(conn, model_name=model_name, tenant_id=tenant_id)
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT max(extracted_at) AS max_extracted_at, count(*) AS profile_count
            FROM security_business_profile
            WHERE tenant_id = %s
            """,
            (tenant_id,),
        )
        prow = cur.fetchone()
        cur.execute(
            """
            SELECT
                count(*) AS chunk_count,
                count(embedding) AS embedded_chunk_count
            FROM security_business_chunk
            WHERE tenant_id = %s
            """,
            (tenant_id,),
        )
        crow = cur.fetchone()
    return CorpusWatermark(
        max_extracted_at=prow["max_extracted_at"] if prow else None,
        profile_count=int(prow["profile_count"]) if prow else 0,
        chunk_count=int(crow["chunk_count"]) if crow else 0,
        embedded_chunk_count=int(crow["embedded_chunk_count"]) if crow else 0,
    )


def load_all_chunk_embeddings(
    conn: psycopg.Connection,
    *,
    embedding_model: str | None = None,
    latest_only: bool = True,
    tenant_id: UUID = DATA_TENANT_ID,
) -> list[ChunkEmbeddingRow]:
    """Load embedded chunks for exact in-process cosine search.

    When ``latest_only=True`` (default), returns only chunks from each security's newest ``ok`` profile.
    """
    params: list[Any] = [tenant_id]
    model_clause = ""
    if embedding_model is not None:
        model_clause = " AND c.embedding_model = %s"
        params.append(embedding_model)

    if latest_only:
        query = f"""
            WITH latest_profiles AS (
                SELECT DISTINCT ON (security_id) id
                FROM security_business_profile
                WHERE tenant_id = %s AND extract_status = 'ok'
                ORDER BY security_id, filing_date DESC, extracted_at DESC, id DESC
            )
            SELECT
                c.id AS chunk_id, c.profile_id, c.security_id, c.section,
                c.chunk_idx, c.chunk_text, c.embedding, c.embedding_model, c.embedding_dim
            FROM security_business_chunk c
            JOIN latest_profiles lp ON lp.id = c.profile_id
            WHERE c.tenant_id = %s AND c.embedding IS NOT NULL{model_clause}
            ORDER BY c.security_id, c.section, c.chunk_idx
        """  # noqa: S608 — static optional clause
        exec_params = (tenant_id, *params)
    else:
        query = f"""
            SELECT
                c.id AS chunk_id, c.profile_id, c.security_id, c.section,
                c.chunk_idx, c.chunk_text, c.embedding, c.embedding_model, c.embedding_dim
            FROM security_business_chunk c
            WHERE c.tenant_id = %s AND c.embedding IS NOT NULL{model_clause}
            ORDER BY c.security_id, c.profile_id, c.section, c.chunk_idx
        """  # noqa: S608 — static optional clause
        exec_params = tuple(params)

    with conn.cursor() as cur:
        cur.execute(query, exec_params)
        rows = cur.fetchall()
    return [
        ChunkEmbeddingRow(
            chunk_id=r["chunk_id"],
            profile_id=r["profile_id"],
            security_id=r["security_id"],
            section=r["section"],
            chunk_idx=r["chunk_idx"],
            chunk_text=r["chunk_text"],
            embedding=bytes(r["embedding"]),
            embedding_model=r["embedding_model"],
            embedding_dim=r["embedding_dim"],
        )
        for r in rows
    ]


def fts_search_chunks(
    conn: psycopg.Connection,
    query: str,
    *,
    limit: int = 100,
    sections: Sequence[str] | None = None,
    latest_only: bool = True,
    tenant_id: UUID = DATA_TENANT_ID,
) -> list[FtsChunkHit]:
    """Run Postgres ``websearch_to_tsquery`` + ``ts_rank_cd`` search over ``security_business_chunk``."""
    cleaned = (query or "").strip()
    if not cleaned or limit <= 0:
        return []
    sec_list: list[str] | None = None
    if sections is not None:
        sec_list = list(sections)
        invalid = set(sec_list) - VALID_CHUNK_SECTIONS
        if invalid:
            raise ValueError(f"invalid chunk section(s): {sorted(invalid)}")
        if not sec_list:
            return []

    section_clause = " AND c.section = ANY(%(sections)s)" if sec_list is not None else ""
    if latest_only:
        cte = """
            WITH latest_profiles AS (
                SELECT DISTINCT ON (security_id) id, form, filing_date, source_url
                FROM security_business_profile
                WHERE tenant_id = %(tenant_id)s AND extract_status = 'ok'
                ORDER BY security_id, filing_date DESC, extracted_at DESC, id DESC
            ),
            q AS (SELECT websearch_to_tsquery('english', %(query)s) AS tsq)
            SELECT
                c.id AS chunk_id, c.profile_id, c.security_id, c.section, c.chunk_idx, c.chunk_text,
                ts_rank_cd(c.chunk_tsv, q.tsq) AS rank,
                lp.form, lp.filing_date, lp.source_url
            FROM security_business_chunk c
            JOIN latest_profiles lp ON lp.id = c.profile_id
            CROSS JOIN q
            WHERE c.tenant_id = %(tenant_id)s
              AND c.chunk_tsv @@ q.tsq
        """
    else:
        cte = """
            WITH q AS (SELECT websearch_to_tsquery('english', %(query)s) AS tsq)
            SELECT
                c.id AS chunk_id, c.profile_id, c.security_id, c.section, c.chunk_idx, c.chunk_text,
                ts_rank_cd(c.chunk_tsv, q.tsq) AS rank,
                p.form, p.filing_date, p.source_url
            FROM security_business_chunk c
            JOIN security_business_profile p ON p.id = c.profile_id
            CROSS JOIN q
            WHERE c.tenant_id = %(tenant_id)s
              AND c.chunk_tsv @@ q.tsq
        """

    sql = (
        f"{cte}{section_clause} "
        "ORDER BY rank DESC, filing_date DESC, c.chunk_idx ASC LIMIT %(limit)s"
    )
    params: dict[str, Any] = {
        "tenant_id": tenant_id,
        "query": cleaned,
        "limit": int(limit),
    }
    if sec_list is not None:
        params["sections"] = sec_list

    with conn.cursor() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()
    return [
        FtsChunkHit(
            chunk_id=r["chunk_id"],
            profile_id=r["profile_id"],
            security_id=r["security_id"],
            section=r["section"],
            chunk_idx=r["chunk_idx"],
            chunk_text=r["chunk_text"],
            rank=float(r["rank"]),
            form=r["form"],
            filing_date=r["filing_date"],
            source_url=r["source_url"],
        )
        for r in rows
    ]


def record_lifecycle_event(
    conn: psycopg.Connection,
    *,
    security_id: UUID,
    cik: str,
    event_kind: str,
    form: str,
    accession: str,
    source_ref: str,
    valid_from: date,
    detail: str | None = None,
    accepted_at: datetime | None = None,
    tenant_id: UUID = DATA_TENANT_ID,
) -> SecurityLifecycleEvent | None:
    """Append one immutable ``fact_security_lifecycle`` row.

    Idempotent: returns ``None`` if ``(tenant_id, security_id, event_kind, accession)`` is already recorded.
    """
    require_write_tenant("fact_security_lifecycle", tenant_id)
    if event_kind not in LIFECYCLE_EVENT_KINDS:
        raise ValueError(
            f"event_kind must be one of {sorted(LIFECYCLE_EVENT_KINDS)}, got {event_kind!r}"
        )
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO fact_security_lifecycle (
                tenant_id, security_id, cik, event_kind, form, accession,
                source_ref, detail, valid_from, accepted_at
            )
            VALUES (
                %(tenant_id)s, %(security_id)s, %(cik)s, %(event_kind)s, %(form)s, %(accession)s,
                %(source_ref)s, %(detail)s, %(valid_from)s, %(accepted_at)s
            )
            ON CONFLICT (tenant_id, security_id, event_kind, accession) DO NOTHING
            RETURNING *
            """,
            {
                "tenant_id": tenant_id,
                "security_id": security_id,
                "cik": cik.strip(),
                "event_kind": event_kind,
                "form": form.strip(),
                "accession": accession.strip(),
                "source_ref": source_ref.strip(),
                "detail": detail,
                "valid_from": valid_from,
                "accepted_at": accepted_at,
            },
        )
        row = cur.fetchone()
    return SecurityLifecycleEvent(**row) if row is not None else None


def list_lifecycle_events_for_securities(
    conn: psycopg.Connection,
    security_ids: Iterable[UUID],
    *,
    event_kinds: Sequence[str] | None = None,
    since: date | None = None,
    tenant_id: UUID = DATA_TENANT_ID,
) -> dict[UUID, list[SecurityLifecycleEvent]]:
    """Return recorded ``fact_security_lifecycle`` rows grouped by ``security_id``, newest first."""
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return {}
    clauses = ["tenant_id = %s", "security_id = ANY(%s)"]
    params: list[Any] = [tenant_id, ids]
    if event_kinds is not None:
        kinds = list(event_kinds)
        if not kinds:
            return {}
        clauses.append("event_kind = ANY(%s)")
        params.append(kinds)
    if since is not None:
        clauses.append("valid_from >= %s")
        params.append(since)

    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT *
            FROM fact_security_lifecycle
            WHERE {' AND '.join(clauses)}
            ORDER BY security_id, valid_from DESC, recorded_at DESC, id DESC
            """,  # noqa: S608 — static clause fragments
            tuple(params),
        )
        rows = cur.fetchall()

    out: dict[UUID, list[SecurityLifecycleEvent]] = {}
    for row in rows:
        ev = SecurityLifecycleEvent(**row)
        out.setdefault(ev.security_id, []).append(ev)
    return out
