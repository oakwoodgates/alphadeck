"""CLI & runner for populating and refreshing the local SEC Business-Description Corpus.

    python -m pipeline.business_corpus --backfill --max-names 100           # dry-run by default
    python -m pipeline.business_corpus --backfill --apply                   # full active US universe
    python -m pipeline.business_corpus --daily --days 3 --apply             # daily-index delta (hand-run)
    python -m pipeline.business_corpus --embed-only --apply                 # backfill embeddings only
    python -m pipeline.business_corpus --backfill --no-live                 # cache-only dev pass

Dry-run by default; ``--apply`` persists. Writes under ``DATA_TENANT_ID``.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any
from uuid import UUID, uuid4

from corpus.embedder import Embedder, get_embedder
from corpus.extract_sections import (
    CORPUS_FORMS,
    ExtractedBusinessProfile,
    extract_profile_for_cik,
)
from db.session import connect
from domain.market_time import market_today
from domain.scopes import DATA_TENANT_ID
from ingest import CacheMiss
from ingest.edgar.client import RECURRING_CACHE_TTL_S, EdgarClient
from ingest.edgar.dailyindex import fetch_daily_index
from securities import master
from skips.tally import Skip, SkipTally


@dataclass
class CorpusRunResult:
    """Structured summary of one business-corpus backfill / daily / embed-only pass."""

    mode: str
    applied: bool
    ciks_considered: int = 0
    profiles_extracted: int = 0
    profiles_unchanged: int = 0
    profiles_no_filing: int = 0
    profiles_section_not_found: int = 0
    chunks_written: int = 0
    chunks_embedded: int = 0
    skipped_cache_miss: int = 0
    # --daily: the window's days, by what became of each one's index (a failed fetch is in ``errors``)
    days_read: int = 0
    days_no_index: int = 0
    days_not_cached: int = 0
    ciks_not_listed: int = 0  # --daily: filers with no company-list entry, never extracted
    names_cut: int = 0  # listed names left out by --max-names
    no_embedder: bool = False  # --embed-only with no embedding provider set: nothing was tried
    errors: list[str] = field(default_factory=list)
    # filings passed over for an unreadable date when a profile's filing was chosen; never an error
    undated: SkipTally[Skip] = field(default_factory=SkipTally)
    edgar_fetches: int = 0

    @property
    def summary(self) -> str:
        verb = "applied" if self.applied else "dry-run"
        parts = [
            f"mode={self.mode} ({verb})",
            f"{self.ciks_considered} CIKs",
            f"{self.profiles_extracted} extracted",
            f"{self.profiles_unchanged} unchanged",
            f"{self.chunks_written} chunks ({self.chunks_embedded} embedded)",
            f"{self.edgar_fetches} EDGAR fetches",
        ]
        if self.profiles_no_filing:
            parts.append(f"{self.profiles_no_filing} no_filing")
        if self.profiles_section_not_found:
            parts.append(f"{self.profiles_section_not_found} section_not_found")
        if self.undated:
            parts.append(f"{len(self.undated)} filing(s) left out for an unreadable date")
        if self.skipped_cache_miss:
            parts.append(f"{self.skipped_cache_miss} cache_miss")
        if self.mode == "daily":
            parts.append(
                f"index days: {self.days_read} read, {self.days_no_index} with none posted, "
                f"{self.days_not_cached} not cached"
            )
            parts.append(f"{self.ciks_not_listed} filers with no company-list entry")
            parts.append(f"{self.names_cut} names cut by --max-names")
        if self.no_embedder:
            parts.append("no embedding provider set: nothing embedded")
        if self.errors:
            parts.append(f"{len(self.errors)} ERRORS")
        return " · ".join(parts)


def _load_corpus_repo() -> Any | None:
    try:
        from repositories import corpus_repo

        return corpus_repo
    except ImportError:
        return None  # quiet: the SQL fallback does the same read and write


def _get_existing_profile(conn: Any, security_id: UUID) -> dict[str, Any] | None:
    repo = _load_corpus_repo()
    if repo is not None and hasattr(repo, "get_profile"):
        row = repo.get_profile(conn, security_id, tenant_id=DATA_TENANT_ID)
        if row is None:
            return None
        return dict(row) if isinstance(row, dict) else vars(row)

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, filing_accession, extract_status
            FROM security_business_profile
            WHERE tenant_id = %s AND security_id = %s
            ORDER BY extracted_at DESC
            LIMIT 1
            """,
            (DATA_TENANT_ID, security_id),
        )
        row = cur.fetchone()
    return dict(row) if row else None


def _persist_profile_and_chunks(
    conn: Any,
    security_id: UUID,
    profile: ExtractedBusinessProfile,
    chunk_embeddings: list[bytes],
    embedder: Embedder,
) -> tuple[UUID | None, int]:
    """Persist profile + chunks under ``DATA_TENANT_ID`` via ``corpus_repo`` (or SQL fallback)."""
    if (
        profile.extract_status == "no_filing"
        or profile.form is None
        or profile.filing_accession is None
        or profile.filing_date is None
        or profile.source_url is None
    ):
        return None, 0

    repo = _load_corpus_repo()
    chunk_payload = [
        {
            "section": section,
            "chunk_idx": chunk_idx,
            "chunk_text": chunk_text,
            "embedding": (
                chunk_embeddings[i] if i < len(chunk_embeddings) and chunk_embeddings[i] else None
            ),
            "embedding_model": (
                embedder.model_name if i < len(chunk_embeddings) and chunk_embeddings[i] else None
            ),
            "embedding_dim": (
                embedder.dim if i < len(chunk_embeddings) and chunk_embeddings[i] else None
            ),
        }
        for i, (section, chunk_idx, chunk_text) in enumerate(profile.chunks)
    ]

    if repo is not None and hasattr(repo, "upsert_profile") and hasattr(repo, "replace_chunks"):
        stored = repo.upsert_profile(
            conn,
            security_id=security_id,
            cik=profile.cik,
            form=profile.form,
            filing_accession=profile.filing_accession,
            filing_date=profile.filing_date,
            accepted_at=profile.accepted_at,
            source_url=profile.source_url,
            item1_text=profile.item1_text or "",
            segment_text=profile.segment_text,
            extract_status=profile.extract_status,
            tenant_id=DATA_TENANT_ID,
        )
        profile_id = stored.id if hasattr(stored, "id") else stored
        repo.replace_chunks(
            conn,
            profile_id=profile_id,
            security_id=security_id,
            chunks=chunk_payload,
            tenant_id=DATA_TENANT_ID,
        )
        return profile_id, len(chunk_payload)

    # Direct SQL fallback matching spec §4.1 schema (DATA_TENANT_ID only).
    profile_id = uuid4()
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO security_business_profile (
                id, tenant_id, security_id, cik, form, filing_accession,
                filing_date, accepted_at, source_url, item1_text, segment_text,
                extract_status, extracted_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
            ON CONFLICT (tenant_id, security_id, filing_accession)
            DO UPDATE SET
                form = EXCLUDED.form,
                filing_date = EXCLUDED.filing_date,
                accepted_at = EXCLUDED.accepted_at,
                source_url = EXCLUDED.source_url,
                item1_text = EXCLUDED.item1_text,
                segment_text = EXCLUDED.segment_text,
                extract_status = EXCLUDED.extract_status,
                extracted_at = now()
            RETURNING id
            """,
            (
                profile_id,
                DATA_TENANT_ID,
                security_id,
                profile.cik,
                profile.form,
                profile.filing_accession,
                profile.filing_date,
                profile.accepted_at,
                profile.source_url,
                profile.item1_text or "",
                profile.segment_text,
                profile.extract_status,
            ),
        )
        row = cur.fetchone()
        if row is not None:
            profile_id = row["id"] if isinstance(row, dict) else row[0]

        cur.execute(
            "DELETE FROM security_business_chunk WHERE tenant_id = %s AND profile_id = %s",
            (DATA_TENANT_ID, profile_id),
        )
        for ch in chunk_payload:
            cur.execute(
                """
                INSERT INTO security_business_chunk (
                    id, tenant_id, profile_id, security_id, section, chunk_idx,
                    chunk_text, embedding, embedding_model, embedding_dim
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    uuid4(),
                    DATA_TENANT_ID,
                    profile_id,
                    security_id,
                    ch["section"],
                    ch["chunk_idx"],
                    ch["chunk_text"],
                    ch["embedding"],
                    ch["embedding_model"],
                    ch["embedding_dim"],
                ),
            )
    return profile_id, len(chunk_payload)


def _is_no_index_day(exc: Exception) -> bool:
    return getattr(getattr(exc, "response", None), "status_code", None) in (403, 404)


def _collect_daily_ciks(
    client: EdgarClient,
    *,
    until: date,
    days: int,
    result: CorpusRunResult,
) -> list[str]:
    """Scan EDGAR daily index for newly filed 10-K / 20-F / 40-F / S-1 / F-1 CIKs. Each day is counted
    on ``result``; a failed fetch, or a filing whose date could not be read, is an entry in its
    ``errors``."""
    ciks: set[str] = set()
    undated: SkipTally[Skip] = SkipTally()
    for offset in range(max(1, days) - 1, -1, -1):
        day = until - timedelta(days=offset)
        try:
            rows = fetch_daily_index(
                client, day, tally=undated, wanted=lambda _cik, _company, form: form in CORPUS_FORMS
            )
        except CacheMiss:
            result.days_not_cached += 1
            continue
        except Exception as exc:  # noqa: BLE001 — per-day isolation
            if _is_no_index_day(exc):
                result.days_no_index += 1
            else:
                result.errors.append(f"{day}: daily index fetch: {exc}")
            continue
        result.days_read += 1
        for row in rows:
            if row.form in CORPUS_FORMS:
                ciks.add(row.cik.zfill(10))
    result.errors.extend(s.line().strip() for s in undated)
    return sorted(ciks)


def run_corpus_ingest(
    conn: Any,
    *,
    mode: str = "backfill",
    apply: bool = False,
    allow_live: bool = True,
    max_names: int | None = None,
    days: int = 3,
    until: date | None = None,
    edgar_client: EdgarClient | None = None,
    embedder: Embedder | None = None,
) -> CorpusRunResult:
    """Run ``backfill``, ``daily``, or ``embed-only`` business-corpus pipeline.

    Strictly writes under ``DATA_TENANT_ID`` only when ``apply=True``.
    """
    result = CorpusRunResult(mode=mode, applied=apply)
    active_embedder = embedder if embedder is not None else get_embedder()

    if mode == "embed-only":
        return _run_embed_only(
            conn, active_embedder, apply=apply, max_names=max_names, result=result
        )

    client = edgar_client or EdgarClient(
        allow_live=allow_live,
        cache_ttl_s=RECURRING_CACHE_TTL_S if mode == "daily" else 12 * 3600,
    )

    if mode == "daily":
        target_day = until or market_today()
        daily_ciks = _collect_daily_ciks(client, until=target_day, days=days, result=result)
        cik_to_sid = master.ids_for_ciks(conn, daily_ciks, tenant_id=DATA_TENANT_ID)
        result.ciks_not_listed = len(daily_ciks) - len(cik_to_sid)
    else:
        cik_to_sid = master.all_cik_primary_ids(conn, tenant_id=DATA_TENANT_ID)

    # Release the read transaction before entering outbound EDGAR / embedding I/O loops.
    conn.rollback()

    items = sorted(cik_to_sid.items())
    if max_names is not None and max_names >= 0:
        result.names_cut = max(0, len(items) - max_names)
        items = items[:max_names]

    for cik, sid in items:
        result.ciks_considered += 1
        try:
            profile = extract_profile_for_cik(
                client,
                cik,
                skips=result.undated.reporter(security_id=None, ticker=None, cik=cik),
            )
        except CacheMiss:
            result.skipped_cache_miss += 1
            continue
        except Exception as exc:  # noqa: BLE001 — per-CIK isolation
            result.errors.append(f"CIK {cik}: {exc}")
            continue

        if (
            profile.extract_status == "no_filing"
            or profile.form is None
            or profile.filing_accession is None
            or profile.filing_date is None
            or profile.source_url is None
        ):
            result.profiles_no_filing += 1
            continue
        if profile.extract_status == "section_not_found":
            result.profiles_section_not_found += 1

        existing = _get_existing_profile(conn, sid)
        conn.rollback()
        if (
            existing is not None
            and profile.filing_accession
            and existing.get("filing_accession") == profile.filing_accession
            and existing.get("extract_status") == profile.extract_status
        ):
            result.profiles_unchanged += 1
            continue

        chunk_texts = [c[2] for c in profile.chunks]
        embeddings = (
            active_embedder.embed_documents(chunk_texts)
            if (chunk_texts and active_embedder.model_name != "none")
            else []
        )
        non_empty_embeddings = sum(1 for b in embeddings if b)
        result.profiles_extracted += 1
        result.chunks_written += len(chunk_texts)
        result.chunks_embedded += non_empty_embeddings

        if apply:
            try:
                _persist_profile_and_chunks(conn, sid, profile, embeddings, active_embedder)
                conn.commit()
            except Exception as exc:  # noqa: BLE001 — isolate DB failure per CIK
                conn.rollback()
                result.errors.append(f"CIK {cik} persist: {exc}")

    result.edgar_fetches = client.live_fetches
    return result


def _run_embed_only(
    conn: Any,
    embedder: Embedder,
    *,
    apply: bool,
    max_names: int | None,
    result: CorpusRunResult,
) -> CorpusRunResult:
    """Backfill embeddings on existing chunks where ``embedding IS NULL`` or model changed."""
    if embedder.model_name == "none":
        result.no_embedder = True
        return result

    limit_clause = ""
    params: list[Any] = [DATA_TENANT_ID, embedder.model_name]
    if max_names is not None and max_names >= 0:
        limit_clause = "LIMIT %s"
        params.append(max_names * 6)

    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT id, security_id, chunk_text
            FROM security_business_chunk
            WHERE tenant_id = %s
              AND (embedding IS NULL OR embedding_model IS DISTINCT FROM %s)
            ORDER BY security_id, chunk_idx
            {limit_clause}
            """,
            tuple(params),
        )
        rows = cur.fetchall()

    # Release the read transaction before outbound embedding HTTP calls.
    conn.rollback()

    if not rows:
        return result

    sids = {r["security_id"] if isinstance(r, dict) else r[1] for r in rows}
    result.ciks_considered = len(sids)

    not_embedded = 0
    batch_size = 64
    for start in range(0, len(rows), batch_size):
        batch = rows[start : start + batch_size]
        ids = [r["id"] if isinstance(r, dict) else r[0] for r in batch]
        texts = [r["chunk_text"] if isinstance(r, dict) else r[2] for r in batch]
        blobs = embedder.embed_documents(texts)
        if not blobs:
            not_embedded += len(ids)
            continue
        for cid, blob in zip(ids, blobs):
            if not blob:
                not_embedded += 1
                continue
            result.chunks_embedded += 1
            if apply:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE security_business_chunk
                        SET embedding = %s, embedding_model = %s, embedding_dim = %s
                        WHERE tenant_id = %s AND id = %s
                        """,
                        (blob, embedder.model_name, embedder.dim, DATA_TENANT_ID, cid),
                    )
        if apply:
            conn.commit()

    if not_embedded:
        result.errors.append(
            f"{not_embedded} chunk(s) not embedded: the embedding provider gave no vector for them"
        )
    return result


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Populate or refresh the SEC Business-Description Corpus (dry-run by default)."
    )
    mode_group = p.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--backfill",
        action="store_true",
        help="extract profiles for all active US issuers in security_master",
    )
    mode_group.add_argument(
        "--daily",
        action="store_true",
        help="scan EDGAR daily index for newly filed 10-K/20-F/40-F/S-1/F-1 filings",
    )
    mode_group.add_argument(
        "--embed-only",
        action="store_true",
        help="generate embeddings for existing corpus chunks lacking current-model vectors",
    )
    p.add_argument(
        "--max-names",
        type=int,
        default=None,
        help="cap the number of issuers processed in this run",
    )
    p.add_argument(
        "--days",
        type=int,
        default=3,
        help="daily-index lookback window in calendar days for --daily (default 3)",
    )
    p.add_argument(
        "--apply",
        action="store_true",
        help="persist changes to Postgres (default is dry-run)",
    )
    p.add_argument(
        "--no-live",
        action="store_true",
        help="cache-only mode (make zero live EDGAR network requests)",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.embed_only:
        mode = "embed-only"
    elif args.daily:
        mode = "daily"
    else:
        mode = "backfill"

    conn = connect()
    try:
        result = run_corpus_ingest(
            conn,
            mode=mode,
            apply=args.apply,
            allow_live=not args.no_live,
            max_names=args.max_names,
            days=args.days,
        )
    finally:
        conn.close()

    print(f"business_corpus: {result.summary}")
    for skip in result.undated:
        print(skip.line())
    for err in result.errors:
        print(f"  ERROR: {err}")
    return 1 if result.errors else 0


if __name__ == "__main__":
    sys.exit(main())
