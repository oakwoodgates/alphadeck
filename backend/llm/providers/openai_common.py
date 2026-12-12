"""What the two OpenAI providers share: the key variable, the default base URL, the error class and the one POST.

``openai`` (Chat Completions, ``openai_compat.py``) and ``openai-responses`` (the Responses API,
``openai_responses.py``) speak different request shapes to the same endpoint family. Both read the same key
(late, from ``ALPHADECK_LLM_OPENAI_API_KEY``), the same base URL (``Settings.openai_base_url``) and the same
reasoning-effort setting, and send through this one POST: no retry, no streaming, an error status raised with the
status and the start of the body, never the key.
"""

from __future__ import annotations

from typing import Any

from llm.providers.base import LLMUnavailable

DEFAULT_BASE_URL = "https://api.openai.com/v1"
# The providers' OWN key variable, on purpose not OPENAI_API_KEY: the corpus embedder auto-detects on that name
# and always posts to api.openai.com, so sharing it would turn on OpenAI embeddings as a side effect and could
# send another server's key to OpenAI.
API_KEY_ENV = "ALPHADECK_LLM_OPENAI_API_KEY"


class OpenAICompatError(RuntimeError):
    """The endpoint answered with an error status. The seams catch it like any SDK error and fail open; the
    message carries the status and the start of the body, never the key."""


def post_json(
    *, base_url: str | None, path: str, api_key: str | None, timeout_s: float, body: dict[str, Any]
) -> dict[str, Any]:
    """The key gate plus one POST to ``{base_url}/{path}``. Raises ``LLMUnavailable`` with no key and
    ``OpenAICompatError`` on a status of 400 or more. httpx is imported HERE so the modules (and the whole suite)
    stay import-clean without a live path."""
    if not api_key:
        raise LLMUnavailable(f"{API_KEY_ENV} not set")

    import httpx  # lazy, like EdgarClient._fetch

    url = (base_url or DEFAULT_BASE_URL).rstrip("/") + "/" + path
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    with httpx.Client(timeout=timeout_s) as client:
        resp = client.post(url, headers=headers, json=body)
    if resp.status_code >= 400:
        raise OpenAICompatError(f"{path} answered HTTP {resp.status_code}: {resp.text[:500]}")
    data = resp.json()
    return data if isinstance(data, dict) else {}
