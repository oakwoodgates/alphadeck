"""Which model failure is an issue for the steward's issue log (``db/ops_issue.py``), decided in ONE place.

Every fail-open handler in a feature module (``keyword_gen``, ``tier_recommendation``, ``flag_explanation``,
``purity_estimate``, ``chain_decomposition``, ``blueprint``) keeps its own log line and fallback, and adds one
call: ``note_failure(seam, exc)``. The rule:

- ``LLMUnavailable`` (live calls disabled, or no key) is NOT an issue: it is the deliberate off switch, the normal
  state in tests, dev and forks. Nothing is reported.
- ``LLMTruncated`` is ``model_call_truncated``: the call ran and its answer was cut off.
- Any other exception is ``model_call_failed``.

The report carries the seam name (``llm.seams.SEAMS``) as its subject and the exception's CLASS name as its
message: never ``str(exc)`` (an SDK error's text can echo the request, a user's thesis), never a user id or a
company (a model call runs for a user's workspace).

``db.ops_issue`` is imported lazily, inside the call, so importing any module of this package still loads no
database module (``tests/llm/test_qualify.py``). ``report`` only enqueues and never raises, so this is safe from
a ``ThreadPoolExecutor`` worker; this function never raises either.

``suppressed()`` turns reporting off while it is open (in every thread): the ``llm.qualify`` host CLI runs inside
it, because it promises to open no database connection and its failures are trials of a model, not platform
issues.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager

from llm.providers.base import LLMTruncated, LLMUnavailable

_log = logging.getLogger("alphadeck.llm")

_suppressed = 0


@contextmanager
def suppressed() -> Iterator[None]:
    """Report nothing while open, from any thread (the ``llm.qualify`` CLI). Nests."""
    global _suppressed
    _suppressed += 1
    try:
        yield
    finally:
        _suppressed -= 1


def issue_kind(exc: BaseException) -> str | None:
    """The issue kind ``exc`` counts as, or ``None`` when it is no issue (``LLMUnavailable``)."""
    if isinstance(exc, LLMUnavailable):
        return None
    if isinstance(exc, LLMTruncated):
        return "model_call_truncated"
    return "model_call_failed"


def note_failure(seam: str, exc: BaseException) -> None:
    """Count one failed model call on ``seam`` in the issue log (see the module). Never raises."""
    try:
        if _suppressed:
            return
        kind = issue_kind(exc)
        if kind is None:
            return
        from db import ops_issue

        ops_issue.report(kind, subject=seam, message=type(exc).__name__)
    except Exception:  # noqa: BLE001 — an issue report never costs the feature its fallback
        try:
            _log.debug("model issue report skipped (fail-open)", exc_info=True)
        except Exception:  # noqa: BLE001
            pass
