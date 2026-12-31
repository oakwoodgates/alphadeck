"""The host's own settings that no test may see, removed from the test process before any test runs."""

from __future__ import annotations

from collections.abc import MutableMapping

# a live vendor key or host: with one set, a test that runs the daily pass or builds a model client could send a
# live, paid request, or read an answer that depends on the machine. The Anthropic and OpenAI SDKs read their own
# variables (key, token, base URL, profile, headers), not only the ones ``Settings`` declares.
_EXACT = ("MASSIVE_API_KEY",)
_PREFIXES = (
    "ALPHADECK_POLYGON_",
    "ANTHROPIC_",
    "OPENAI_",
    "ALPHADECK_ANTHROPIC_",
    "ALPHADECK_OPENAI_",
    "ALPHADECK_LLM_",
    "ALPHADECK_EMBEDDING_",
)


def host_only(environ: MutableMapping[str, str]) -> list[str]:
    """The names in ``environ`` a test must not see, whatever their case (Windows ignores it)."""
    return [n for n in environ if n.upper() in _EXACT or n.upper().startswith(_PREFIXES)]


def strip_host_env(environ: MutableMapping[str, str]) -> None:
    for name in host_only(environ):
        del environ[name]
