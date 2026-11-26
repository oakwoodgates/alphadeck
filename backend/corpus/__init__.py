"""Local SEC Business-Description Corpus Engine (`backend/corpus/`).

Deterministic extraction of 10-K Item 1, 20-F Item 4, 40-F Business Overview, S-1/F-1
Business/Prospectus Summary, and Segment Footnotes; pluggable dense float16 BYTEA
embeddings; and hybrid Postgres FTS + exact cosine Reciprocal Rank Fusion search.
"""

from corpus.embedder import (
    DEFAULT_OPENAI_MODEL,
    DEFAULT_VOYAGE_MODEL,
    Embedder,
    NoOpEmbedder,
    OpenAIEmbedder,
    VoyageEmbedder,
    batch_cosine_similarities,
    cosine_similarity,
    get_embedder,
    pack_f16,
    unpack_f16,
)
from corpus.extract_sections import (
    ANNUAL_FORMS,
    CORPUS_FORMS,
    IPO_FORMS,
    MAX_SECTION_CHARS,
    ExtractedBusinessProfile,
    chunk_section,
    extract_item1_10k,
    extract_item4_annual,
    extract_profile_for_cik,
    extract_s1_business,
    extract_segment_text,
)
from corpus.search import (
    RRF_K,
    CorpusMatch,
    CorpusWatermark,
    clear_embedding_cache,
    fuse_rrf,
    hybrid_search,
)

__all__ = [
    "ANNUAL_FORMS",
    "CORPUS_FORMS",
    "DEFAULT_OPENAI_MODEL",
    "DEFAULT_VOYAGE_MODEL",
    "IPO_FORMS",
    "MAX_SECTION_CHARS",
    "RRF_K",
    "CorpusMatch",
    "CorpusWatermark",
    "Embedder",
    "ExtractedBusinessProfile",
    "NoOpEmbedder",
    "OpenAIEmbedder",
    "VoyageEmbedder",
    "batch_cosine_similarities",
    "chunk_section",
    "clear_embedding_cache",
    "cosine_similarity",
    "extract_item1_10k",
    "extract_item4_annual",
    "extract_profile_for_cik",
    "extract_s1_business",
    "extract_segment_text",
    "fuse_rrf",
    "get_embedder",
    "hybrid_search",
    "pack_f16",
    "unpack_f16",
]
