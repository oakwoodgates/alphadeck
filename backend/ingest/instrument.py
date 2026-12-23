"""The instrumentation seam low-level clients report into: measurement only.

Holds the ``ContextVar`` the pass meter (``pipeline.pass_timings.PassTimer``) is made active
through, so ``ingest`` never imports ``pipeline``, plus two hooks: ``timed(leg)`` times a call and
``note(kind, n)`` adds to a counter on the innermost open leg. With no active meter each hook is a
no-op. Fail-open: the wrapped call runs, returns and raises exactly as it would unwrapped.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from contextvars import ContextVar
from typing import Any, TypeVar

F = TypeVar("F", bound=Callable[..., Any])

# The ACTIVE pass meter (``pipeline.pass_timings.PassTimer``), or None. A ContextVar, not a module global: a
# Workbench request served by another thread of the same process never reports into a running pass.
ACTIVE: ContextVar[Any] = ContextVar("alphadeck_pass_meter", default=None)


def note(kind: str, n: float = 1) -> None:
    """Add ``n`` to counter ``kind`` on the active meter's innermost open leg; a no-op with no meter."""
    meter = ACTIVE.get()
    if meter is not None:
        meter.safe_note(kind, n)


def timed(leg: str) -> Callable[[F], F]:
    """``timed("form4")(fn)(...)`` — or ``@timed("form4")`` on a definition — times each call of ``fn`` as
    ``leg`` on the meter active AT CALL TIME (so a decorated module-level function is timed inside a pass and
    untouched outside one). The call's result and exceptions pass through unchanged."""

    def deco(fn: F) -> F:
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            meter = ACTIVE.get()
            if meter is None:
                return fn(*args, **kwargs)
            frame = meter.safe_enter(leg)
            try:
                return fn(*args, **kwargs)
            finally:
                if frame is not None:
                    meter.safe_exit(frame)

        try:
            functools.update_wrapper(wrapper, fn)
        except Exception:  # noqa: BLE001  # quiet: the wrapper only loses its display name
            pass
        return wrapper  # type: ignore[return-value]

    return deco
