"""Which model failure is an issue for the steward's issue log, decided in one place.

Each feature's fail-open handler calls ``note_failure``; a provider whose answer does not parse
calls ``note_unreadable``. ``LLMUnavailable`` is the deliberate off switch and is not reported. A
report carries the seam and a class name or fixed phrase, never ``str(exc)``, model output, a user
or a company. ``db.ops_issue`` is imported lazily; nothing here raises.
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
    kind = issue_kind(exc)
    if kind is not None:
        _report(kind, seam, type(exc).__name__)


def note_unreadable(seam: str | None) -> None:
    """Count one model answer that was not the JSON object asked for. ``seam`` is ``None`` for a client built
    outside the seam table. Never raises."""
    _report("model_answer_unreadable", seam, "the answer was not in the form asked for")


def _report(kind: str, seam: str | None, message: str) -> None:
    try:
        if _suppressed:
            return
        from db import ops_issue

        ops_issue.report(kind, subject=seam, message=message)
    except (
        Exception
    ):  # noqa: BLE001  # quiet: ``report`` counts its own losses; only a failed import gets here
        try:
            _log.debug("model issue report skipped (fail-open)", exc_info=True)
        except Exception:  # noqa: BLE001
            pass  # quiet: the log line itself failed, so nothing is left to write to
