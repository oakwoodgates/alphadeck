"""The nightly pass's own steps that failed while the pass carried on: what its record keeps, and Admin's read.

The passenger legs have their own block (``passenger_failures``). This covers the steps before the record is
written: the ones whose own block carries the fault (the split sources on ``split_detect``, the insider scans on
theirs), and any step under ``FAILED_STEPS_KEY`` (step -> what failed). Reporting only: never paged, never a verdict. Pure.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from notify.escape import one_line

FAILED_STEPS_KEY = "failed_steps"
CATCH_UP_READ = "catch_up_read"
SPLIT_LIST = "split_list"
SPLIT_CALLOFFS = "split_calloffs"
JUMP_SCAN = "split_jumps"
MASSIVE_REFERENCE = "massive_reference"
AMENDMENT_SWEEP = "insider_amendment_sweep"
AMENDMENT_SCAN = "insider_amendment_scan"
HOLD_SCAN = "insider_hold_scan"
# the run record's blocks (``insider_amendment_scan.BLOCK``, ``insider_hold_scan.BLOCK``)
_AMENDMENTS, _HOLDS = "insider_amendments", "insider_holds"

TEXT_CHARS = 200
# the class name that leads a stored error ("OperationalError: ..."), and the phrase shown when none does
_ERROR_CLASS = re.compile(r"([A-Z][A-Za-z0-9_]{0,59})(?::\s|:?$)")
NO_ERROR_CLASS = "no error type recorded"
_FAILED, _PARTIAL = "failed: ", "on ("  # ``SplitDetector.start``'s two statuses that lost something


def failure_text(exc: BaseException) -> str:
    return one_line(f"{type(exc).__name__}: {exc}", TEXT_CHARS)


def error_class(error: object) -> str:
    """The class name a stored error leads with, else ``NO_ERROR_CLASS``. The rest of the text (which can
    carry a URL, a path or a query) never leaves the server."""
    m = _ERROR_CLASS.match(str(error))
    return m.group(1) if m else NO_ERROR_CLASS


@dataclass(frozen=True)
class StepRead:
    """What one pass says of a step: ``what`` went wrong in plain words and its ``detail``. A new step's
    detail is its ``error_class``, never the error's own text."""

    what: str
    detail: str | None


def _split_block(doc: Mapping[str, Any]) -> Mapping[str, Any] | None:
    block = doc.get("split_detect")
    return block if isinstance(block, Mapping) and block.get("evaluated") is True else None


def _split_list(doc: Mapping[str, Any]) -> StepRead | None:
    status = str((_split_block(doc) or {}).get("polygon") or "")
    if status.startswith(_FAILED):
        return StepRead(
            "Massive.com's split list could not be read, so splits rest on SEC filings and price jumps",
            status[len(_FAILED) :],
        )
    if status.startswith(_PARTIAL):
        return StepRead(
            "Massive.com's split list was read in part", status[len(_PARTIAL) :].rstrip(")")
        )
    return None


def _split_calloffs(doc: Mapping[str, Any]) -> StepRead | None:
    error = (_split_block(doc) or {}).get("called_off_error")
    if not error:
        return None
    return StepRead(
        "The check for canceled splits failed, so a filing that cancels a listed split was not matched to it",
        str(error),
    )


def _noted(
    step: str, what: str, detail: Callable[[object], str] = error_class
) -> Callable[[Mapping[str, Any]], StepRead | None]:
    """The reader of a step the pass notes under ``FAILED_STEPS_KEY``."""

    def read(doc: Mapping[str, Any]) -> StepRead | None:
        block = doc.get(FAILED_STEPS_KEY)
        error = block.get(step) if isinstance(block, Mapping) else None
        return StepRead(what, detail(error)) if error else None

    return read


def _on_block(
    key: str, field: str, what: str
) -> tuple[Callable[[Mapping[str, Any]], bool], Callable[[Mapping[str, Any]], StepRead | None]]:
    """``(ran, read)`` for a step whose fault is ``field`` of its own block ``key``. A block that
    neither finished its scan nor carries a fault says nothing of the step."""

    def fault(doc: Mapping[str, Any]) -> object:
        block = doc.get(key)
        return block.get(field) if isinstance(block, Mapping) else None

    def ran(doc: Mapping[str, Any]) -> bool:
        block = doc.get(key)
        return isinstance(block, Mapping) and (
            block.get("evaluated") is True or bool(block.get("error") or fault(doc))
        )

    def read(doc: Mapping[str, Any]) -> StepRead | None:
        error = fault(doc)
        return StepRead(what, error_class(error)) if error else None

    return ran, read


# step -> (did this pass run it, what it says went wrong)
_STEPS: dict[
    str, tuple[Callable[[Mapping[str, Any]], bool], Callable[[Mapping[str, Any]], StepRead | None]]
] = {
    SPLIT_LIST: (lambda d: _split_block(d) is not None, _split_list),
    SPLIT_CALLOFFS: (lambda d: _split_block(d) is not None, _split_calloffs),
    CATCH_UP_READ: (
        lambda d: True,
        _noted(
            CATCH_UP_READ,
            "The catch-up could not read which theses were already recorded on time, so it ran every one again",
            detail=str,
        ),
    ),
    JUMP_SCAN: (
        lambda d: True,
        _noted(
            JUMP_SCAN,
            "The check for price jumps that look like an unlisted split failed, so that night's report named "
            "none; the Splits card still lists them",
        ),
    ),
    MASSIVE_REFERENCE: (
        lambda d: True,
        _noted(
            MASSIVE_REFERENCE,
            "Massive.com's word on the stopped price feeds was not read in full, so some of them show nothing "
            "from it",
        ),
    ),
    AMENDMENT_SWEEP: _on_block(
        _AMENDMENTS,
        "sweep_error",
        "The step that applies stored Form 4/A corrections before the calls failed, so that night's calls may "
        "have read insider rows a correction changes",
    ),
    AMENDMENT_SCAN: _on_block(
        _AMENDMENTS,
        "error",
        "The check for Form 4/A corrections that need your decision failed, so a new one is not announced until "
        "it runs clean; the Insiders tab still lists them",
    ),
    HOLD_SCAN: _on_block(
        _HOLDS,
        "error",
        "The check for held insider rows failed, so a new one is not announced until it runs clean; the Insiders "
        "tab still lists them",
    ),
}


@dataclass(frozen=True)
class FailedStep:
    """A step that went wrong on the newest pass that ran it. ``passes`` = how many such passes running,
    ``since`` = the as-of of the oldest of them."""

    step: str
    what: str
    detail: str | None
    passes: int
    since: date | None


def failed_steps(
    live: Iterable[Mapping[str, Any]], asof_of: Callable[[Mapping[str, Any]], date | None]
) -> list[FailedStep]:
    """The steps wrong now, over the finished live passes ``live`` (newest first): each is judged on the
    newest pass that ran it, and leaves once a later one runs it clean."""
    docs = list(live)
    out: list[FailedStep] = []
    for step, (ran, read) in _STEPS.items():
        newest: StepRead | None = None
        passes, since = 0, None
        for doc in docs:
            if not ran(doc):
                continue  # quiet: that pass did not run the step, so it says nothing of it
            found = read(doc)
            if found is None:
                break
            newest = newest or found
            passes, since = passes + 1, asof_of(doc)
        if newest is not None:
            out.append(FailedStep(step, newest.what, newest.detail, passes, since))
    return out
