"""Which model failure is an issue for the steward's issue log, decided in one place.

Each feature's fail-open handler calls ``note_failure(seam, exc)``. ``LLMUnavailable`` is the
deliberate off switch and is not reported; ``LLMTruncated`` is ``model_call_truncated``; anything
else is ``model_call_failed``. The report carries the seam name and the exception's class name,
never ``str(exc)``, a user or a company. ``db.ops_issue`` is imported lazily; nothing here raises.
``suppressed()`` turns reporting off while open.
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
            pass  # quiet: the log line itself failed, so nothing is left to write to
