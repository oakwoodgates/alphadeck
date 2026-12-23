"""What the two OpenAI providers share: the key variable, the default base URL, the error class, the
one POST and the model check.

Chat Completions (``openai_compat.py``) and the Responses API (``openai_responses.py``) read the
same key (``ALPHADECK_LLM_OPENAI_API_KEY``), base URL and reasoning-effort setting. The POST has no
retry and no streaming, and an error carries the status and error identifiers only, never the body.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import quote

from llm.providers.base import (
    NO_KEY,
    UNREACHABLE,
    LLMUnavailable,
    ModelCheck,
    answered,
    found_words,
    no_answer,
    not_found_words,
)

_log = logging.getLogger("alphadeck.llm")

DEFAULT_BASE_URL = "https://api.openai.com/v1"
# The providers' OWN key variable, on purpose not OPENAI_API_KEY: the corpus embedder auto-detects on that name
# and always posts to api.openai.com, so sharing it would turn on OpenAI embeddings as a side effect and could
# send another server's key to OpenAI.
API_KEY_ENV = "ALPHADECK_LLM_OPENAI_API_KEY"


class OpenAICompatError(RuntimeError):
    """The endpoint answered with an error status (``status_code``).

    The message carries only the status and short ``error.type`` / ``error.code`` identifiers, never
    the body, which can echo request content or a key prefix.
    """

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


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
        kind = ", ".join(f"{k} {v}" for k, v in _error_fields(resp) if v)
        raise OpenAICompatError(
            f"{path} answered HTTP {resp.status_code}" + (f" ({kind})" if kind else ""),
            status_code=resp.status_code,
        )
    data = resp.json()
    return data if isinstance(data, dict) else {}


def note_unreadable_answer(tool: str, seam: str | None) -> None:
    """Log and count a finished answer whose call to ``tool`` carried no JSON object. Never the answer itself."""
    from llm.issues import note_unreadable  # lazy: llm.issues imports this package

    _log.warning("LLM tool call '%s' returned arguments that are not a JSON object", tool)
    note_unreadable(seam)


def _error_code(resp: Any) -> str | None:
    """``error.code`` of an error body, or None when the body is not that JSON shape."""
    try:
        data = resp.json()
    except Exception:  # noqa: BLE001 - any unreadable body has no code
        return None  # quiet: a body with no code; the check then answers with the HTTP status
    err = data.get("error") if isinstance(data, dict) else None
    code = err.get("code") if isinstance(err, dict) else None
    return code if isinstance(code, str) else None


_ERROR_ID_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")


def _error_fields(resp: Any) -> list[tuple[str, str | None]]:
    """``[("type", ...), ("code", ...)]`` of an error body, each kept only when it is a short identifier (a value
    with spaces or other text could be the request echoed back, so it is dropped, never quoted)."""
    try:
        data = resp.json()
    except Exception:  # noqa: BLE001 - any unreadable body has neither
        return []  # quiet: the raised error still carries the HTTP status
    err = data.get("error") if isinstance(data, dict) else None
    if not isinstance(err, dict):
        return []
    out: list[tuple[str, str | None]] = []
    for key in ("type", "code"):
        val = err.get(key)
        out.append((key, val if isinstance(val, str) and _ERROR_ID_RE.match(val) else None))
    return out


def check_model(
    *, provider: str, base_url: str | None, api_key: str | None, model: str, timeout_s: float
) -> ModelCheck:
    """Both OpenAI providers' model check: one ``GET {base_url}/models/{model}``, no retry. Never
    raises.

    ``not_found`` only on HTTP 404 with ``error.code`` ``model_not_found``; anything else that is
    not a 2xx is ``unverified``. The detail never holds the key or a response body.
    """
    if not api_key:
        return ModelCheck("unverified", NO_KEY)
    try:
        import httpx  # lazy, like post_json
    except ImportError:  # quiet: the answer is unverified, with this reason shown
        return ModelCheck("unverified", "The HTTP client is not installed.")
    url = (base_url or DEFAULT_BASE_URL).rstrip("/") + "/models/" + quote(model, safe=":")
    try:
        with httpx.Client(timeout=timeout_s) as client:
            resp = client.get(url, headers={"Authorization": f"Bearer {api_key}"})
    except httpx.TimeoutException:  # quiet: the answer says the provider timed out
        return ModelCheck("unverified", no_answer(timeout_s))
    except httpx.HTTPError:  # quiet: the answer says the provider was unreachable
        return ModelCheck("unverified", UNREACHABLE)
    except Exception as e:  # noqa: BLE001 - a check never raises; only the error's class is logged
        _log.warning(
            "OpenAI model check failed: %s", type(e).__name__
        )  # quiet: the answer below is unverified, with its reason shown
        return ModelCheck("unverified", "The check failed before the provider answered.")
    status = resp.status_code
    if 200 <= status < 300:
        return ModelCheck("found", found_words(provider, model))
    if status == 404 and _error_code(resp) == "model_not_found":
        return ModelCheck("not_found", not_found_words(provider, model))
    if status == 404:
        return ModelCheck("unverified", "This endpoint offers no model lookup (HTTP 404).")
    return ModelCheck("unverified", answered(status))
