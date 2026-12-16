"""Load the LLM system prompts from ``backend/llm/prompts/*.md``.

Tool schemas and user-message builders stay in code. A missing file raises ``PromptNotFound``
(a deploy bug, not the seams' fail-open). Newlines are normalized and the ends stripped, so the
model-visible text does not depend on line endings. Cached after the first read unless
``Settings.prompt_reload`` is set. Files are read relative to ``__file__``.
"""

from __future__ import annotations

from pathlib import Path

from domain.settings import get_settings

_PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
_cache: dict[str, str] = {}


class PromptNotFound(RuntimeError):
    """A prompt file is missing — a deploy error, deliberately NOT fail-open (distinct from a missing key)."""


def _normalize(raw: str) -> str:
    """CRLF/CR -> LF, then strip leading/trailing newlines — so a line-ending or trailing-newline artifact
    can't drift the prompt the model receives. (Strips only newline chars, never content or other whitespace.)
    """
    return raw.replace("\r\n", "\n").replace("\r", "\n").strip("\n")


def load_prompt(name: str) -> str:
    """Return the system prompt ``name`` (``backend/llm/prompts/{name}.md``), newline-normalized.

    Cached after first read unless ``Settings.prompt_reload`` is set. Raises ``PromptNotFound`` if the file is
    missing (a deploy bug — callers MUST invoke this OUTSIDE their fail-open path so it isn't swallowed).
    """
    reload = get_settings().prompt_reload
    if not reload and name in _cache:
        return _cache[name]
    path = _PROMPTS_DIR / f"{name}.md"
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise PromptNotFound(f"prompt file not found: {path}") from exc
    text = _normalize(raw)
    if not reload:
        _cache[name] = text
    return text
