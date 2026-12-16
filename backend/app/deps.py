from __future__ import annotations

from uuid import UUID

import psycopg
from fastapi import Depends, HTTPException, Request

from app.auth import CurrentUser, require_user
from app.db_conn import get_conn  # re-exported: the one connection dependency (app/db_conn.py)
from app.llm_routing import seam_client
from domain.thesis import Thesis
from ingest.edgar.client import RECURRING_CACHE_TTL_S, EdgarClient
from llm.client import LLMClient
from repositories import thesis_repo

__all__ = ["get_conn"]  # re-exported from app.db_conn (moved there so app.auth can depend on it)


WORKSPACE_HEADER = "X-Alphadeck-Workspace"


def get_workspace(request: Request, user: CurrentUser = Depends(require_user)) -> UUID:
    """The workspace a request reads and writes: the caller's own (``user.workspace_id``).

    Only the system principal, which has no workspace, names one in the ``X-Alphadeck-Workspace``
    header; any other caller's header is ignored. A system request without a well-formed header
    answers 400."""
    if user.principal != "system":
        return user.workspace_id
    raw = request.headers.get(WORKSPACE_HEADER)
    if not raw:
        raise HTTPException(
            status_code=400,
            detail=f"the system principal must name a workspace in the {WORKSPACE_HEADER} header",
        )
    try:
        return UUID(raw.strip())
    except ValueError:
        raise HTTPException(
            status_code=400, detail=f"{WORKSPACE_HEADER} must be a workspace id (a UUID)"
        ) from None


def get_thesis_or_404(
    thesis_id: UUID,
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> Thesis:
    """Load the thesis for a ``/{thesis_id}`` route from the CALLER'S workspace, or raise 404 — the one ownership
    choke point (a thesis in another workspace is "not found", never "forbidden": its existence is not revealed).
    ``get_conn`` is request-cached, so this shares the route's connection (and the fixture conn under the test
    override)."""
    thesis = thesis_repo.get(conn, thesis_id, workspace=workspace)
    if thesis is None:
        raise HTTPException(status_code=404, detail="thesis not found")
    return thesis


def get_llm_client() -> LLMClient:
    """The live LLM client for the flag-explanation drafter. Overridden in tests with a fake;
    fail-open (no ``ANTHROPIC_API_KEY``: no explanation)."""
    return seam_client("flag")


def get_decompose_client() -> LLMClient:
    """The live LLM client for the narrative-to-chain decompose seam, on its own dials
    (``llm_decompose_*``). Overridden in tests with a fake; fail-open (no ``ANTHROPIC_API_KEY``: the
    draft endpoint returns an empty draft)."""
    return seam_client("decompose")


def get_research_client() -> LLMClient:
    """The live LLM client for the narrative-to-chain research pass, on its own dials
    (``llm_research_*``). Overridden in tests with a fake; fail-open (no ``ANTHROPIC_API_KEY``: the
    research pass is skipped)."""
    return seam_client("research")


def get_edgar_client() -> EdgarClient:
    """The live EDGAR client for EDGAR-first discovery; overridden in tests with a fake EFTS client.
    """
    return EdgarClient(allow_live=True)


def get_platform_sec_client() -> EdgarClient:
    """The SEC client for the steward's "Extract now" (``POST
    /admin/platform-values/{id}/extract``).

    Built on the recurring cache dial (``RECURRING_CACHE_TTL_S``), so a click re-reads the cached
    companyfacts file instead of re-downloading it each time. Overridden in tests with a fake.
    """
    return EdgarClient(allow_live=True, cache_ttl_s=RECURRING_CACHE_TTL_S)


def get_keyword_client() -> LLMClient:
    """The live LLM client for the thesis-to-keyword generator, on its own dials
    (``llm_keyword_*``). Overridden in tests with a fake; fail-open (no ``ANTHROPIC_API_KEY``: no
    keywords)."""
    return seam_client("keyword")


def get_tier_rec_client() -> LLMClient:
    """The live LLM client for the tier recommender (invariant 10), on its own dials
    (``llm_tier_rec_*``). Overridden in tests with a fake; fail-open (no ``ANTHROPIC_API_KEY``: no
    recommendation)."""
    return seam_client("tier_rec")


def get_purity_client() -> LLMClient:
    """The live LLM client for the purity-estimate drafter, on its own dials (``llm_purity_*``).
    Overridden in tests with a fake; fail-open (no ``ANTHROPIC_API_KEY``: no proposed value)."""
    return seam_client("purity")


def body_at_most(max_bytes: int, what: str):  # noqa: ANN201 — returns a FastAPI dependency
    """A route dependency: refuse (413) a request whose body is larger than ``max_bytes``. Reads the size cheaply,
    never re-serializing anything: the declared ``Content-Length`` first, then the length of the raw body bytes the
    framework already holds (``Request.body()`` is cached, so this is no second copy)."""

    async def _check(request: Request) -> None:
        declared = request.headers.get("content-length", "")
        too_large = declared.isdigit() and int(declared) > max_bytes
        if not too_large:
            too_large = len(await request.body()) > max_bytes
        if too_large:
            raise HTTPException(
                status_code=413,
                detail=f"The {what} is larger than {max_bytes // (1024 * 1024)} MB, so it was not saved.",
            )

    return _check
