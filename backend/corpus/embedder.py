"""Pluggable dense embedder & float16 BYTEA vector math (`backend/corpus/embedder.py`).

No mandatory ML or numeric dependencies: float16 pack/unpack and L2-normalized cosine
similarity run in pure Python stdlib (``struct`` + ``math``), with an automatic optional
``numpy`` fast path when installed. Every network embedder fails open (logging a warning
and returning empty bytes so FTS-only search continues undisturbed), and says so to an open
``watch_failures``.
"""

from __future__ import annotations

import logging
import math
import os
import struct
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Protocol, runtime_checkable

try:  # Optional acceleration — never a mandatory dependency.
    import numpy as _np  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover  # quiet: plain Python gives the same scores
    _np = None

_log = logging.getLogger("alphadeck.corpus.embedder")

VOYAGE_API_URL = "https://api.voyageai.com/v1/embeddings"
OPENAI_API_URL = "https://api.openai.com/v1/embeddings"

DEFAULT_VOYAGE_MODEL = "voyage-finance-2"
DEFAULT_OPENAI_MODEL = "text-embedding-3-small"

_MODEL_DIMS: dict[str, int] = {
    "voyage-finance-2": 1024,
    "voyage-3": 1024,
    "voyage-3-lite": 512,
    "text-embedding-3-small": 1536,
    "text-embedding-3-large": 3072,
    "text-embedding-ada-002": 1536,
}

_failures: ContextVar[list[str] | None] = ContextVar("embedding_failures", default=None)


@contextmanager
def watch_failures() -> Iterator[list[str]]:
    """Collect the model name of every provider call that gave no vectors while open, in this thread.

    An empty vector looks the same as a text with nothing near it, so a caller that must tell the two
    apart reads this list. ``NoOpEmbedder`` (no provider set up) is never a failure."""
    failed: list[str] = []
    token = _failures.set(failed)
    try:
        yield failed
    finally:
        _failures.reset(token)


def _note_failed_call(model_name: str) -> None:
    failed = _failures.get()
    if failed is not None:
        failed.append(model_name)


@runtime_checkable
class Embedder(Protocol):
    """Protocol implemented by every corpus embedding provider."""

    model_name: str
    dim: int

    def embed_documents(self, texts: list[str]) -> list[bytes]:
        """Return one float16 L2-normalized ``BYTEA`` blob per input document (or ``[]`` for NoOp)."""
        ...

    def embed_query(self, text: str) -> bytes:
        """Return one float16 L2-normalized ``BYTEA`` blob for a query (or ``b""`` on NoOp/failure)."""
        ...


def pack_f16(vec: Sequence[float]) -> bytes:
    """L2-normalize ``vec`` to unit length and pack as little-endian IEEE-754 float16 bytes.

    Normalizing on pack means cosine similarity between any two packed vectors is a pure dot
    product. An empty vector returns ``b""``; a zero-norm vector packs as zeros without raising.
    """
    n = len(vec)
    if n == 0:
        return b""
    if _np is not None:
        arr = _np.asarray(vec, dtype=_np.float32)
        norm = float(_np.linalg.norm(arr))
        if norm > 0.0:
            arr = arr / norm
        return arr.astype("<f2").tobytes()

    floats = [float(x) for x in vec]
    norm_sq = math.fsum(x * x for x in floats)
    if norm_sq > 0.0:
        inv_norm = 1.0 / math.sqrt(norm_sq)
        floats = [x * inv_norm for x in floats]
    return struct.pack(f"<{n}e", *floats)


def unpack_f16(blob: bytes | bytearray | memoryview) -> list[float]:
    """Unpack little-endian IEEE-754 float16 bytes back into a Python ``list[float]``."""
    if not blob:
        return []
    raw = bytes(blob)
    if len(raw) % 2 != 0:
        raise ValueError(f"float16 buffer length must be even, got {len(raw)}")
    if _np is not None:
        return _np.frombuffer(raw, dtype="<f2").astype(_np.float32).tolist()
    n = len(raw) // 2
    return list(struct.unpack(f"<{n}e", raw))


def cosine_similarity(
    a: bytes | bytearray | memoryview,
    b: bytes | bytearray | memoryview,
) -> float:
    """Exact dot-product cosine similarity over two L2-normalized float16 ``BYTEA`` blobs.

    Returns ``0.0`` if either blob is empty; raises ``ValueError`` if non-empty lengths differ.
    Clamps to ``[-1.0, 1.0]`` to absorb float16 rounding at the endpoints.
    """
    if not a or not b:
        return 0.0
    if len(a) != len(b):
        raise ValueError(f"embedding byte length mismatch: {len(a)} != {len(b)}")
    if len(a) % 2 != 0:
        raise ValueError(f"float16 buffer length must be even, got {len(a)}")

    if _np is not None:
        va = _np.frombuffer(a, dtype="<f2").astype(_np.float32)
        vb = _np.frombuffer(b, dtype="<f2").astype(_np.float32)
        dot = float(_np.dot(va, vb))
    else:
        n = len(a) // 2
        fmt = f"<{n}e"
        ua = struct.unpack(fmt, a)
        ub = struct.unpack(fmt, b)
        dot = math.fsum(x * y for x, y in zip(ua, ub))

    if dot > 1.0:
        return 1.0
    if dot < -1.0:
        return -1.0
    return dot


def batch_cosine_similarities(
    query_blob: bytes | bytearray | memoryview,
    doc_blobs: Sequence[bytes | bytearray | memoryview],
) -> list[float]:
    """Compute cosine similarities between one query blob and many document blobs."""
    if not query_blob or not doc_blobs:
        return [0.0] * len(doc_blobs)
    q_len = len(query_blob)
    if _np is not None:
        q = _np.frombuffer(query_blob, dtype="<f2").astype(_np.float32)
        out = [0.0] * len(doc_blobs)
        valid_idx: list[int] = []
        valid_rows: list[bytes] = []
        for i, blob in enumerate(doc_blobs):
            if blob and len(blob) == q_len:
                valid_idx.append(i)
                valid_rows.append(bytes(blob))
        if valid_rows:
            mat = _np.frombuffer(b"".join(valid_rows), dtype="<f2").reshape(len(valid_rows), -1)
            scores = mat.astype(_np.float32) @ q
            _np.clip(scores, -1.0, 1.0, out=scores)
            for idx, score in zip(valid_idx, scores.tolist()):
                out[idx] = float(score)
        return out

    n = q_len // 2
    fmt = f"<{n}e"
    uq = struct.unpack(fmt, query_blob)
    out_py: list[float] = []
    for blob in doc_blobs:
        if not blob or len(blob) != q_len:
            out_py.append(0.0)
            continue  # quiet: the search reads only vectors one model stored, all of one length
        ud = struct.unpack(fmt, blob)
        dot = math.fsum(x * y for x, y in zip(uq, ud))
        out_py.append(1.0 if dot > 1.0 else (-1.0 if dot < -1.0 else dot))
    return out_py


class NoOpEmbedder:
    """FTS-only fallback embedder: produces no vectors and makes zero network calls."""

    model_name: str = "none"
    dim: int = 0

    def embed_documents(self, texts: list[str]) -> list[bytes]:
        return []

    def embed_query(self, text: str) -> bytes:
        return b""


class VoyageEmbedder:
    """Voyage AI dense embedder (default ``voyage-finance-2``), batched and fail-open."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model_name: str = DEFAULT_VOYAGE_MODEL,
        batch_size: int = 64,
        timeout_s: float = 30.0,
        api_url: str = VOYAGE_API_URL,
    ) -> None:
        self._api_key = api_key if api_key is not None else os.environ.get("VOYAGE_API_KEY", "")
        self.model_name = model_name
        self.dim = _MODEL_DIMS.get(model_name, 1024)
        self._batch_size = max(1, batch_size)
        self._timeout_s = timeout_s
        self._api_url = api_url

    def _call(self, texts: list[str], *, input_type: str) -> list[bytes]:
        if not texts:
            return []
        if not self._api_key:
            _log.warning("voyage embedder: VOYAGE_API_KEY unset; failing open to empty embeddings")
            _note_failed_call(self.model_name)
            return [b"" for _ in texts]

        import httpx

        results: list[bytes] = []
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        try:
            with httpx.Client(timeout=self._timeout_s) as http:
                for start in range(0, len(texts), self._batch_size):
                    batch = texts[start : start + self._batch_size]
                    resp = http.post(
                        self._api_url,
                        headers=headers,
                        json={
                            "model": self.model_name,
                            "input": batch,
                            "input_type": input_type,
                        },
                    )
                    resp.raise_for_status()
                    payload = resp.json()
                    rows = sorted(payload.get("data", []), key=lambda item: item.get("index", 0))
                    if len(rows) != len(batch):
                        raise ValueError(
                            f"voyage returned {len(rows)} embeddings for batch of {len(batch)}"
                        )
                    for row in rows:
                        vec = row["embedding"]
                        if self.dim <= 0 and vec:
                            self.dim = len(vec)
                        results.append(pack_f16(vec))
        except Exception as exc:  # noqa: BLE001  # quiet: told to ``watch_failures``
            _log.warning("voyage embedder failed (%s); failing open to empty embeddings", exc)
            _note_failed_call(self.model_name)
            return [b"" for _ in texts]
        return results

    def embed_documents(self, texts: list[str]) -> list[bytes]:
        return self._call(texts, input_type="document")

    def embed_query(self, text: str) -> bytes:
        if not text.strip():
            return b""
        res = self._call([text], input_type="query")
        return res[0] if res else b""


class OpenAIEmbedder:
    """OpenAI dense embedder (default ``text-embedding-3-small``), batched and fail-open."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model_name: str = DEFAULT_OPENAI_MODEL,
        batch_size: int = 64,
        timeout_s: float = 30.0,
        api_url: str = OPENAI_API_URL,
    ) -> None:
        self._api_key = api_key if api_key is not None else os.environ.get("OPENAI_API_KEY", "")
        self.model_name = model_name
        self.dim = _MODEL_DIMS.get(model_name, 1536)
        self._batch_size = max(1, batch_size)
        self._timeout_s = timeout_s
        self._api_url = api_url

    def _call(self, texts: list[str]) -> list[bytes]:
        if not texts:
            return []
        if not self._api_key:
            _log.warning("openai embedder: OPENAI_API_KEY unset; failing open to empty embeddings")
            _note_failed_call(self.model_name)
            return [b"" for _ in texts]

        import httpx

        results: list[bytes] = []
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        try:
            with httpx.Client(timeout=self._timeout_s) as http:
                for start in range(0, len(texts), self._batch_size):
                    batch = texts[start : start + self._batch_size]
                    resp = http.post(
                        self._api_url,
                        headers=headers,
                        json={"model": self.model_name, "input": batch},
                    )
                    resp.raise_for_status()
                    payload = resp.json()
                    rows = sorted(payload.get("data", []), key=lambda item: item.get("index", 0))
                    if len(rows) != len(batch):
                        raise ValueError(
                            f"openai returned {len(rows)} embeddings for batch of {len(batch)}"
                        )
                    for row in rows:
                        vec = row["embedding"]
                        if self.dim <= 0 and vec:
                            self.dim = len(vec)
                        results.append(pack_f16(vec))
        except Exception as exc:  # noqa: BLE001  # quiet: told to ``watch_failures``
            _log.warning("openai embedder failed (%s); failing open to empty embeddings", exc)
            _note_failed_call(self.model_name)
            return [b"" for _ in texts]
        return results

    def embed_documents(self, texts: list[str]) -> list[bytes]:
        return self._call(texts)

    def embed_query(self, text: str) -> bytes:
        if not text.strip():
            return b""
        res = self._call([text])
        return res[0] if res else b""


def get_embedder(provider: str | None = None) -> Embedder:
    """Resolve the active embedding provider from ``provider`` or ``ALPHADECK_EMBEDDING_PROVIDER``.

    Defaults to ``voyage`` when ``VOYAGE_API_KEY`` is set, else ``openai`` when ``OPENAI_API_KEY``
    is set, else ``none`` (``NoOpEmbedder`` — FTS-only fallback).
    """
    chosen = (
        (provider if provider is not None else os.environ.get("ALPHADECK_EMBEDDING_PROVIDER", ""))
        .strip()
        .lower()
    )
    model_override = os.environ.get("ALPHADECK_EMBEDDING_MODEL", "").strip()

    if not chosen:
        if os.environ.get("VOYAGE_API_KEY", "").strip():
            chosen = "voyage"
        elif os.environ.get("OPENAI_API_KEY", "").strip():
            chosen = "openai"
        else:
            chosen = "none"

    if chosen == "voyage":
        return VoyageEmbedder(model_name=model_override or DEFAULT_VOYAGE_MODEL)
    if chosen == "openai":
        return OpenAIEmbedder(model_name=model_override or DEFAULT_OPENAI_MODEL)
    if chosen == "none":
        return NoOpEmbedder()

    _log.warning("unknown embedding provider %r; falling back to NoOpEmbedder", chosen)
    return NoOpEmbedder()


__all__ = [
    "DEFAULT_OPENAI_MODEL",
    "DEFAULT_VOYAGE_MODEL",
    "Embedder",
    "NoOpEmbedder",
    "OpenAIEmbedder",
    "VoyageEmbedder",
    "batch_cosine_similarities",
    "cosine_similarity",
    "get_embedder",
    "pack_f16",
    "unpack_f16",
    "watch_failures",
]
